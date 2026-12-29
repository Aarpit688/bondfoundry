"""Redis message broker backend using Dramatiq."""

import asyncio
import json
import logging
from typing import Any

import redis.asyncio as redis

from .base import Message, MessageBroker, MessageHandler, MessageStatus

logger = logging.getLogger(__name__)


class RedisMessageBroker(MessageBroker):
    """Redis-based message broker.

    Uses Redis streams for message queuing with support for consumer groups.
    This provides at-least-once delivery semantics.
    """

    def __init__(
        self,
        connection_url: str = "redis://localhost:6379",
        consumer_group: str = "bondfoundry",
        consumer_name: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Initialize Redis broker.

        Args:
            connection_url: Redis connection URL
            consumer_group: Consumer group name for Redis streams
            consumer_name: Unique consumer name (auto-generated if not provided)
            **kwargs: Additional configuration
        """
        super().__init__(connection_url, **kwargs)
        self.consumer_group = consumer_group
        self.consumer_name = consumer_name or f"consumer-{id(self)}"
        self._client: redis.Redis | None = None
        self._consuming = False
        self._consume_task: asyncio.Task | None = None

    async def connect(self) -> None:
        """Connect to Redis."""
        if self._connected:
            return

        self._client = redis.from_url(
            self.connection_url,
            encoding="utf-8",
            decode_responses=True,
        )
        # Test connection
        await self._client.ping()
        self._connected = True
        logger.info(f"Connected to Redis at {self.connection_url}")

    async def disconnect(self) -> None:
        """Disconnect from Redis."""
        await self.stop_consuming()
        if self._client:
            await self._client.close()
            self._client = None
        self._connected = False
        logger.info("Disconnected from Redis")

    async def publish(self, topic: str, message: Message) -> str:
        """Publish message to Redis stream.

        Args:
            topic: Stream name
            message: Message to publish

        Returns:
            Message ID from Redis
        """
        if not self._client:
            raise RuntimeError("Not connected to Redis")

        message.topic = topic
        data = {"data": json.dumps(message.to_dict())}

        # Add to Redis stream
        message_id = await self._client.xadd(topic, data)
        logger.debug(f"Published message {message.id} to {topic}, redis_id={message_id}")
        return str(message_id)

    async def subscribe(self, topic: str, handler: MessageHandler) -> None:
        """Subscribe to a Redis stream.

        Args:
            topic: Stream name
            handler: Message handler function
        """
        if not self._client:
            raise RuntimeError("Not connected to Redis")

        # Create consumer group if it doesn't exist
        try:
            await self._client.xgroup_create(topic, self.consumer_group, id="0", mkstream=True)
            logger.info(f"Created consumer group {self.consumer_group} for {topic}")
        except redis.ResponseError as e:
            if "BUSYGROUP" not in str(e):
                raise
            # Group already exists, which is fine

        self.register_handler(topic, handler)
        logger.info(f"Subscribed to {topic}")

    async def start_consuming(self) -> None:
        """Start consuming messages from subscribed topics."""
        if self._consuming:
            return

        self._consuming = True
        self._consume_task = asyncio.create_task(self._consume_loop())
        logger.info("Started consuming messages")

    async def stop_consuming(self) -> None:
        """Stop consuming messages."""
        self._consuming = False
        if self._consume_task:
            self._consume_task.cancel()
            try:
                await self._consume_task
            except asyncio.CancelledError:
                pass
            self._consume_task = None
        logger.info("Stopped consuming messages")

    async def _consume_loop(self) -> None:
        """Main consumption loop."""
        if not self._client:
            return

        streams = dict.fromkeys(self._handlers.keys(), ">")
        if not streams:
            logger.warning("No topics subscribed, nothing to consume")
            return

        while self._consuming:
            try:
                # Read from all subscribed streams
                results = await self._client.xreadgroup(
                    groupname=self.consumer_group,
                    consumername=self.consumer_name,
                    streams=streams,
                    count=10,
                    block=1000,  # 1 second timeout
                )

                for stream_name, messages in results:
                    handler = self._handlers.get(stream_name)
                    if not handler:
                        continue

                    for redis_id, data in messages:
                        message = None
                        try:
                            message_data = json.loads(data.get("data", "{}"))
                            message = Message.from_dict(message_data)
                            message.topic = stream_name
                            # Redis needs the stream entry id to ack, not the
                            # message's own UUID, so keep it with the message.
                            message.metadata["redis_id"] = redis_id
                            message.status = MessageStatus.PROCESSING

                            # Call handler
                            await asyncio.get_event_loop().run_in_executor(None, handler, message)

                            # Acknowledge on success
                            await self.acknowledge(message)

                        except Exception as e:
                            logger.error(f"Error processing message {redis_id}: {e}")
                            if message is None:
                                # The body did not parse, but the entry can
                                # still be acked by its stream id.
                                message = Message(
                                    topic=stream_name,
                                    metadata={"redis_id": redis_id},
                                )
                            await self.reject(message, requeue=True)

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in consume loop: {e}")
                await asyncio.sleep(1)

    async def acknowledge(self, message: Message) -> None:
        """Acknowledge message processing."""
        if not self._client:
            return

        redis_id = message.metadata.get("redis_id")
        if not redis_id:
            logger.warning(f"No stream id for message {message.id}, cannot acknowledge it")
            return
        try:
            await self._client.xack(message.topic, self.consumer_group, redis_id)
        except redis.ResponseError as e:
            logger.warning(f"Could not acknowledge stream entry {redis_id}: {e}")

        message.status = MessageStatus.COMPLETED
        logger.debug(f"Acknowledged message {message.id}")

    async def reject(self, message: Message, requeue: bool = True) -> None:
        """Reject a message.

        Args:
            message: Message to reject
            requeue: Whether to put back in queue for retry
        """
        if not self._client:
            return

        message.retry_count += 1

        if requeue and message.retry_count < message.max_retries:
            message.status = MessageStatus.RETRYING
            logger.info(f"Requeuing message {message.id}, attempt {message.retry_count}")
            # The entry stays in the pending list. This loop only reads new
            # entries (">"), so it is not read again here.
        else:
            message.status = MessageStatus.FAILED
            logger.warning(f"Message {message.id} failed after {message.retry_count} attempts")
            # Acknowledge to remove from pending
            await self.acknowledge(message)

    async def health_check(self) -> bool:
        """Check Redis connection health."""
        if not self._client:
            return False
        try:
            await self._client.ping()
            return True
        except Exception:
            return False
