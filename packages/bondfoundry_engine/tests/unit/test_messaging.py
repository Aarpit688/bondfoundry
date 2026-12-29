"""Unit tests for messaging module."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from bondfoundry.messaging.base import Message, MessageBroker, MessageStatus
from bondfoundry.messaging.factory import BrokerType, get_broker


class TestMessage:
    """Test Message class."""

    def test_message_creation(self):
        """Test creating a message."""
        message = Message(
            topic="trades",
            payload={"isin": "US912828XG55", "quantity": 1000},
        )

        assert message.topic == "trades"
        assert message.payload["isin"] == "US912828XG55"
        assert message.status == MessageStatus.PENDING
        assert message.retry_count == 0
        assert message.max_retries == 3

    def test_message_to_dict(self):
        """Test message serialization."""
        message = Message(
            id="test-123",
            topic="trades",
            payload={"amount": 100},
        )

        data = message.to_dict()

        assert data["id"] == "test-123"
        assert data["topic"] == "trades"
        assert data["payload"]["amount"] == 100
        assert data["status"] == "pending"

    def test_message_from_dict(self):
        """Test message deserialization."""
        data = {
            "id": "test-456",
            "topic": "curves",
            "payload": {"currency": "EUR"},
            "status": "completed",
            "retry_count": 2,
            "max_retries": 5,
            "created_at": "2024-01-15T10:00:00",
            "metadata": {"source": "api"},
        }

        message = Message.from_dict(data)

        assert message.id == "test-456"
        assert message.topic == "curves"
        assert message.payload["currency"] == "EUR"
        assert message.status == MessageStatus.COMPLETED
        assert message.retry_count == 2
        assert message.max_retries == 5

    def test_message_roundtrip(self):
        """Test message serialization/deserialization roundtrip."""
        original = Message(
            topic="eod",
            payload={"portfolio_id": "PORT001", "as_of": "2024-01-15"},
            metadata={"priority": "high"},
        )

        data = original.to_dict()
        restored = Message.from_dict(data)

        assert restored.id == original.id
        assert restored.topic == original.topic
        assert restored.payload == original.payload
        assert restored.status == original.status


class TestMessageStatus:
    """Test MessageStatus enum."""

    def test_status_values(self):
        """Test status enum values."""
        assert MessageStatus.PENDING.value == "pending"
        assert MessageStatus.PROCESSING.value == "processing"
        assert MessageStatus.COMPLETED.value == "completed"
        assert MessageStatus.FAILED.value == "failed"
        assert MessageStatus.RETRYING.value == "retrying"


class TestBrokerType:
    """Test BrokerType enum."""

    def test_broker_types(self):
        """Test broker type enum values."""
        assert BrokerType.REDIS.value == "redis"
        assert BrokerType.KAFKA.value == "kafka"
        assert BrokerType.SQS.value == "sqs"


class TestBrokerFactory:
    """Test broker factory."""

    def test_get_redis_broker(self):
        """Test creating Redis broker."""
        broker = get_broker(BrokerType.REDIS, "redis://localhost:6379")

        assert broker is not None
        assert broker.connection_url == "redis://localhost:6379"
        assert not broker.is_connected

    def test_get_broker_with_string_type(self):
        """Test creating broker with string type."""
        broker = get_broker("redis", "redis://localhost:6379")

        assert broker is not None

    def test_get_kafka_broker(self):
        """Test creating Kafka broker (if aiokafka available)."""
        try:
            broker = get_broker(BrokerType.KAFKA, "localhost:9092")
            assert broker is not None
            assert broker.connection_url == "localhost:9092"
        except ImportError:
            pytest.skip("aiokafka not installed")

    def test_get_sqs_broker(self):
        """Test creating SQS broker (if aioboto3 available)."""
        try:
            broker = get_broker(BrokerType.SQS, "us-east-1")
            assert broker is not None
            assert broker.connection_url == "us-east-1"
        except ImportError:
            pytest.skip("aioboto3 not installed")

    def test_invalid_broker_type(self):
        """Test error for invalid broker type."""
        with pytest.raises(ValueError):
            get_broker("invalid", "localhost")


class TestRedisMessageBroker:
    """Test Redis message broker (unit tests without actual Redis)."""

    def test_broker_initialization(self):
        """Test broker initialization."""
        from bondfoundry.messaging.redis_backend import RedisMessageBroker

        broker = RedisMessageBroker(
            connection_url="redis://localhost:6379",
            consumer_group="test-group",
            consumer_name="test-consumer",
        )

        assert broker.connection_url == "redis://localhost:6379"
        assert broker.consumer_group == "test-group"
        assert broker.consumer_name == "test-consumer"
        assert not broker.is_connected

    def test_register_handler(self):
        """Test handler registration."""
        from bondfoundry.messaging.redis_backend import RedisMessageBroker

        broker = RedisMessageBroker("redis://localhost:6379")

        def handler(msg: Message) -> None:
            pass

        broker.register_handler("trades", handler)

        assert "trades" in broker._handlers
        assert broker._handlers["trades"] == handler

    @staticmethod
    def _broker_with_fake_client():
        from bondfoundry.messaging.redis_backend import RedisMessageBroker

        broker = RedisMessageBroker("redis://localhost:6379", consumer_group="test-group")
        broker._client = AsyncMock()
        return broker

    def test_acknowledge_uses_stream_id_not_message_uuid(self):
        broker = self._broker_with_fake_client()
        message = Message(topic="trades", metadata={"redis_id": "1700000000000-0"})

        asyncio.run(broker.acknowledge(message))

        broker._client.xack.assert_awaited_once_with(
            "trades", "test-group", "1700000000000-0"
        )

    def test_acknowledge_without_stream_id_does_not_call_xack(self):
        broker = self._broker_with_fake_client()

        asyncio.run(broker.acknowledge(Message(topic="trades")))

        broker._client.xack.assert_not_awaited()

    def test_unparseable_body_is_still_acknowledged_by_stream_id(self):
        # When the body cannot be parsed, the consume loop builds a fallback
        # message carrying only the stream id and topic. Rejecting it without
        # requeue must still ack that entry.
        broker = self._broker_with_fake_client()
        fallback = Message(topic="trades", metadata={"redis_id": "1700000000001-0"})

        asyncio.run(broker.reject(fallback, requeue=False))

        broker._client.xack.assert_awaited_once_with(
            "trades", "test-group", "1700000000001-0"
        )


class TestMessageBrokerProtocol:
    """Test that brokers follow the protocol."""

    def test_redis_broker_is_message_broker(self):
        """Test Redis broker implements MessageBroker."""
        from bondfoundry.messaging.redis_backend import RedisMessageBroker

        broker = RedisMessageBroker("redis://localhost:6379")
        assert isinstance(broker, MessageBroker)

    def test_kafka_broker_is_message_broker(self):
        """Test Kafka broker implements MessageBroker."""
        try:
            from bondfoundry.messaging.kafka_backend import KafkaMessageBroker

            broker = KafkaMessageBroker("localhost:9092")
            assert isinstance(broker, MessageBroker)
        except ImportError:
            pytest.skip("aiokafka not installed")

    def test_sqs_broker_is_message_broker(self):
        """Test SQS broker implements MessageBroker."""
        try:
            from bondfoundry.messaging.sqs_backend import SQSMessageBroker

            broker = SQSMessageBroker("us-east-1")
            assert isinstance(broker, MessageBroker)
        except ImportError:
            pytest.skip("aioboto3 not installed")
