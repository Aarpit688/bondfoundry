# BondFoundry API Tutorial

A hands-on guide to using the BondFoundry API, from basics to advanced workflows.

## Prerequisites

1. BondFoundry running locally:
   ```bash
   docker compose up -d
   # Or: uv run uvicorn bondfoundry.main:app --reload
   ```

2. API available at `http://localhost:8000`

3. Tools: `curl`, `jq` (optional), or use the Swagger UI at `/docs`

---

## Part 1: Getting Started

### Check API Health

```bash
curl http://localhost:8000/health | jq
```

Response:
```json
{
  "status": "healthy",
  "service": "bondfoundry-api",
  "version": "0.1.0",
  "timestamp": "2024-01-15T10:00:00.000Z",
  "checks": {
    "database": "ok",
    "redis": "ok"
  }
}
```

### Explore API Documentation

Visit `http://localhost:8000/docs` for interactive Swagger documentation.

---

## Part 2: Managing Instruments

### Create an Instrument

Create a US Treasury bond:

```bash
curl -X POST http://localhost:8000/api/v1/instruments/ \
  -H "Content-Type: application/json" \
  -d '{
    "isin": "US912828XG55",
    "issuer": "US Treasury",
    "currency": "USD",
    "coupon": 2.5,
    "frequency": "semiannual",
    "day_count": "ACT/ACT",
    "issue_date": "2022-01-15",
    "maturity_date": "2027-01-15",
    "face_value": 100
  }' | jq
```

Response:
```json
{
  "id": 1,
  "isin": "US912828XG55",
  "issuer": "US Treasury",
  "currency": "USD",
  "coupon": 2.5,
  "frequency": "semiannual",
  "day_count": "ACT/ACT",
  "issue_date": "2022-01-15",
  "maturity_date": "2027-01-15",
  "face_value": 100,
  "calendar": null,
  "created_at": "2024-01-15",
  "updated_at": "2024-01-15"
}
```

### Create More Instruments

```bash
# German Bund (zero coupon)
curl -X POST http://localhost:8000/api/v1/instruments/ \
  -H "Content-Type: application/json" \
  -d '{
    "isin": "DE0001102309",
    "issuer": "Federal Republic of Germany",
    "currency": "EUR",
    "coupon": 0.0,
    "frequency": "annual",
    "day_count": "ACT/ACT",
    "issue_date": "2019-03-08",
    "maturity_date": "2029-03-11",
    "face_value": 100
  }'

# UK Gilt
curl -X POST http://localhost:8000/api/v1/instruments/ \
  -H "Content-Type: application/json" \
  -d '{
    "isin": "GB00B128DH60",
    "issuer": "UK Government",
    "currency": "GBP",
    "coupon": 4.25,
    "frequency": "semiannual",
    "day_count": "ACT/365",
    "issue_date": "2018-01-22",
    "maturity_date": "2049-12-07",
    "face_value": 100
  }'
```

### List Instruments

```bash
curl "http://localhost:8000/api/v1/instruments/?limit=10&offset=0" | jq
```

Response:
```json
{
  "items": [
    {
      "isin": "US912828XG55",
      "issuer": "US Treasury",
      "currency": "USD",
      "coupon": 2.5,
      ...
    },
    ...
  ],
  "total": 3,
  "limit": 10,
  "offset": 0
}
```

### Get Single Instrument

```bash
curl http://localhost:8000/api/v1/instruments/US912828XG55 | jq
```

### Search Instruments

```bash
curl "http://localhost:8000/api/v1/instruments/search/Treasury" | jq
```

### Bulk Upload Instruments

```bash
curl -X POST http://localhost:8000/api/v1/instruments/bulk \
  -H "Content-Type: application/json" \
  -d '{
    "instruments": [
      {
        "isin": "US912828ZT09",
        "issuer": "US Treasury",
        "currency": "USD",
        "coupon": 1.625,
        "frequency": "semiannual",
        "day_count": "ACT/ACT",
        "issue_date": "2020-05-15",
        "maturity_date": "2030-05-15"
      },
      {
        "isin": "US912828YK68",
        "issuer": "US Treasury",
        "currency": "USD",
        "coupon": 2.875,
        "frequency": "semiannual",
        "day_count": "ACT/ACT",
        "issue_date": "2019-08-15",
        "maturity_date": "2049-08-15"
      }
    ],
    "overwrite_existing": false
  }' | jq
```

---

## Part 3: Yield Curves

### Ingest a Curve (Mock Provider)

```bash
curl -X POST http://localhost:8000/api/v1/curves/ingest \
  -H "Content-Type: application/json" \
  -d '{
    "currency": "USD",
    "date": "2024-01-15",
    "source": "mock"
  }' | jq
```

Response:
```json
{
  "success": true,
  "curve_id": 1,
  "message": "Curve ingested successfully",
  "points_count": 9
}
```

### Get Curve Data

```bash
curl "http://localhost:8000/api/v1/curves/?currency=USD&date_from=2024-01-15&date_to=2024-01-15" | jq
```

Response:
```json
{
  "id": 1,
  "date": "2024-01-15",
  "currency": "USD",
  "type": "PAR",
  "source": "mock",
  "points": [
    {"term": 0.25, "rate": 0.052, "maturity_date": "2024-04-15"},
    {"term": 0.5, "rate": 0.051, "maturity_date": "2024-07-15"},
    {"term": 1, "rate": 0.048, "maturity_date": "2025-01-15"},
    {"term": 2, "rate": 0.045, "maturity_date": "2026-01-15"},
    {"term": 5, "rate": 0.043, "maturity_date": "2029-01-15"},
    {"term": 10, "rate": 0.0445, "maturity_date": "2034-01-15"},
    {"term": 30, "rate": 0.046, "maturity_date": "2054-01-15"}
  ],
  "created_at": "2024-01-15"
}
```

### Interpolate Rate

Get a rate for a specific term:

```bash
curl -X POST http://localhost:8000/api/v1/curves/interpolate \
  -H "Content-Type: application/json" \
  -d '{
    "curve_id": 1,
    "term": 3.5
  }' | jq
```

Response:
```json
{
  "term": 3.5,
  "rate": 0.044,
  "rate_percent": 4.4,
  "method": "linear"
}
```

### Ingest EUR Curve (ECB Provider)

```bash
curl -X POST http://localhost:8000/api/v1/curves/ingest \
  -H "Content-Type: application/json" \
  -d '{
    "currency": "EUR",
    "source": "ecb"
  }' | jq
```

---

## Part 4: Trade Booking

### Book a Buy Trade

```bash
curl -X POST http://localhost:8000/api/v1/trades/ \
  -H "Content-Type: application/json" \
  -d '{
    "portfolio_id": "FUND001",
    "isin": "US912828XG55",
    "trade_date": "2024-01-15",
    "settle_date": "2024-01-17",
    "side": "BUY",
    "quantity": 1000000,
    "price": 98.75,
    "currency": "USD",
    "counterparty": "DEALER001"
  }' | jq
```

Response:
```json
{
  "id": 1,
  "portfolio_id": "FUND001",
  "isin": "US912828XG55",
  "trade_date": "2024-01-15",
  "settle_date": "2024-01-17",
  "side": "BUY",
  "quantity": 1000000,
  "price": 98.75,
  "currency": "USD",
  "counterparty": "DEALER001",
  "source": "API",
  "created_at": "2024-01-15",
  "signed_quantity": 1000000
}
```

### Book More Trades

```bash
# Another buy
curl -X POST http://localhost:8000/api/v1/trades/ \
  -H "Content-Type: application/json" \
  -d '{
    "portfolio_id": "FUND001",
    "isin": "DE0001102309",
    "trade_date": "2024-01-15",
    "settle_date": "2024-01-17",
    "side": "BUY",
    "quantity": 500000,
    "price": 85.25,
    "currency": "EUR",
    "counterparty": "DEALER002"
  }'

# A sell trade
curl -X POST http://localhost:8000/api/v1/trades/ \
  -H "Content-Type: application/json" \
  -d '{
    "portfolio_id": "FUND001",
    "isin": "US912828XG55",
    "trade_date": "2024-01-16",
    "settle_date": "2024-01-18",
    "side": "SELL",
    "quantity": 200000,
    "price": 99.00,
    "currency": "USD",
    "counterparty": "DEALER001"
  }'
```

### Query Trades

```bash
# All trades for a portfolio
curl "http://localhost:8000/api/v1/trades/?portfolio_id=FUND001" | jq

# Filter by ISIN
curl "http://localhost:8000/api/v1/trades/?isin=US912828XG55" | jq

# Filter by date range
curl "http://localhost:8000/api/v1/trades/?trade_date_from=2024-01-15&trade_date_to=2024-01-16" | jq
```

---

## Part 5: Positions

### Get Portfolio Positions

```bash
curl "http://localhost:8000/api/v1/positions/?portfolio_id=FUND001" | jq
```

Response:
```json
{
  "portfolio_id": "FUND001",
  "as_of": "2024-01-16",
  "positions": [
    {
      "id": 1,
      "portfolio_id": "FUND001",
      "isin": "US912828XG55",
      "as_of": "2024-01-16",
      "quantity": 800000,
      "cost_basis": 98.75,
      "is_long": true,
      "is_short": false,
      "is_flat": false
    },
    {
      "id": 2,
      "portfolio_id": "FUND001",
      "isin": "DE0001102309",
      "as_of": "2024-01-16",
      "quantity": 500000,
      "cost_basis": 85.25,
      "is_long": true,
      "is_short": false,
      "is_flat": false
    }
  ]
}
```

### Get Position Summary

```bash
curl "http://localhost:8000/api/v1/positions/FUND001/summary" | jq
```

Response:
```json
{
  "portfolio_id": "FUND001",
  "as_of": "2024-01-16",
  "total_positions": 2,
  "active_positions": 2,
  "long_positions": 2,
  "short_positions": 0
}
```

---

## Part 6: Pricing

### Price a Bond

```bash
curl -X POST http://localhost:8000/api/v1/pricing/price \
  -H "Content-Type: application/json" \
  -d '{
    "isin": "US912828XG55",
    "as_of": "2024-01-15",
    "settlement_date": "2024-01-17"
  }' | jq
```

Response:
```json
{
  "isin": "US912828XG55",
  "as_of": "2024-01-15",
  "settlement_date": "2024-01-17",
  "clean_price": 98.7532,
  "dirty_price": 99.1234,
  "accrued_interest": 0.3702,
  "yield_to_maturity": 0.0485,
  "currency": "USD",
  "curve_date": "2024-01-15"
}
```

### Calculate Risk Metrics

```bash
curl -X POST http://localhost:8000/api/v1/pricing/risk \
  -H "Content-Type: application/json" \
  -d '{
    "isin": "US912828XG55",
    "as_of": "2024-01-15",
    "position_size": 1000000
  }' | jq
```

Response:
```json
{
  "isin": "US912828XG55",
  "as_of": "2024-01-15",
  "dv01": 45.23,
  "duration": 4.52,
  "convexity": 23.45,
  "position_size": 1000000
}
```

### Run Scenario Analysis

```bash
curl -X POST http://localhost:8000/api/v1/pricing/scenario \
  -H "Content-Type: application/json" \
  -d '{
    "isin": "US912828XG55",
    "as_of": "2024-01-15",
    "shift_type": "parallel",
    "magnitude_bp": 100,
    "position_size": 1000000
  }' | jq
```

Response:
```json
{
  "isin": "US912828XG55",
  "as_of": "2024-01-15",
  "shift_type": "parallel",
  "magnitude_bp": 100,
  "base_value": 987532.00,
  "scenario_value": 942345.00,
  "pnl": -45187.00,
  "pnl_percent": -4.58
}
```

### Run Shift Ladder

```bash
curl -X POST http://localhost:8000/api/v1/pricing/shift-ladder \
  -H "Content-Type: application/json" \
  -d '{
    "isin": "US912828XG55",
    "as_of": "2024-01-15",
    "shifts_bp": [-100, -50, -25, 25, 50, 100],
    "position_size": 1000000
  }' | jq
```

Response:
```json
{
  "isin": "US912828XG55",
  "as_of": "2024-01-15",
  "base_price": 98.7532,
  "results": {
    "-100": 45187.00,
    "-50": 22456.00,
    "-25": 11178.00,
    "25": -11178.00,
    "50": -22456.00,
    "100": -45187.00
  }
}
```

---

## Part 7: Reports

### Run EOD Valuation

```bash
curl -X POST http://localhost:8000/api/v1/reports/eod \
  -H "Content-Type: application/json" \
  -d '{
    "portfolio_id": "FUND001",
    "as_of": "2024-01-15",
    "force_recalculate": false
  }' | jq
```

Response:
```json
{
  "report_id": 1,
  "portfolio_id": "FUND001",
  "as_of": "2024-01-15",
  "status": "completed",
  "total_market_value": 1217157.00,
  "total_dv01": 63.45,
  "position_count": 2,
  "successful": 2,
  "failed": 0,
  "errors": []
}
```

### Run Portfolio Scenario

```bash
curl -X POST http://localhost:8000/api/v1/reports/scenario \
  -H "Content-Type: application/json" \
  -d '{
    "portfolio_id": "FUND001",
    "as_of": "2024-01-15",
    "shift_type": "parallel",
    "magnitude_bp": 100
  }' | jq
```

Response:
```json
{
  "report_id": 2,
  "portfolio_id": "FUND001",
  "as_of": "2024-01-15",
  "scenario_name": "Parallel +100bp",
  "shift_type": "parallel",
  "magnitude_bp": 100,
  "base_value": 1217157.00,
  "scenario_value": 1152345.00,
  "total_pnl": -64812.00,
  "pnl_percent": -5.32,
  "position_count": 2
}
```

### Get Report Details

```bash
curl http://localhost:8000/api/v1/reports/1 | jq
```

Response:
```json
{
  "id": 1,
  "portfolio_id": "FUND001",
  "as_of": "2024-01-15",
  "type": "eod",
  "status": "completed",
  "payload": {
    "total_market_value": 1217157.00,
    "total_dv01": 63.45
  },
  "created_at": "2024-01-15T10:30:00Z",
  "items": [
    {
      "id": 1,
      "isin": "US912828XG55",
      "quantity": 800000,
      "clean_price": 98.7532,
      "dirty_price": 99.1234,
      "accrued_interest": 0.3702,
      "market_value": 792987.20,
      "dv01": 36.18,
      "duration": 4.52
    },
    {
      "id": 2,
      "isin": "DE0001102309",
      "quantity": 500000,
      "clean_price": 85.25,
      "dirty_price": 85.25,
      "accrued_interest": 0,
      "market_value": 426250.00,
      "dv01": 27.27,
      "duration": 6.38
    }
  ]
}
```

### List Reports

```bash
curl "http://localhost:8000/api/v1/reports/?portfolio_id=FUND001&limit=10" | jq
```

---

## Part 8: Complete Workflow Example

Here's a complete workflow from start to finish:

```bash
#!/bin/bash
# Complete BondFoundry workflow

BASE_URL="http://localhost:8000/api/v1"

echo "1. Creating instruments..."
curl -s -X POST $BASE_URL/instruments/ \
  -H "Content-Type: application/json" \
  -d '{
    "isin": "US912828TEST",
    "issuer": "US Treasury",
    "currency": "USD",
    "coupon": 3.0,
    "frequency": "semiannual",
    "day_count": "ACT/ACT",
    "issue_date": "2023-01-15",
    "maturity_date": "2028-01-15",
    "face_value": 100
  }' | jq .isin

echo "2. Ingesting yield curve..."
curl -s -X POST $BASE_URL/curves/ingest \
  -H "Content-Type: application/json" \
  -d '{
    "currency": "USD",
    "date": "2024-01-15",
    "source": "mock"
  }' | jq .points_count

echo "3. Booking trades..."
curl -s -X POST $BASE_URL/trades/ \
  -H "Content-Type: application/json" \
  -d '{
    "portfolio_id": "TEST_PORTFOLIO",
    "isin": "US912828TEST",
    "trade_date": "2024-01-15",
    "settle_date": "2024-01-17",
    "side": "BUY",
    "quantity": 5000000,
    "price": 99.50,
    "currency": "USD"
  }' | jq .id

echo "4. Checking positions..."
curl -s "$BASE_URL/positions/?portfolio_id=TEST_PORTFOLIO" | jq '.positions[0].quantity'

echo "5. Pricing the bond..."
curl -s -X POST $BASE_URL/pricing/price \
  -H "Content-Type: application/json" \
  -d '{
    "isin": "US912828TEST",
    "as_of": "2024-01-15"
  }' | jq '{clean_price, dirty_price, ytm: .yield_to_maturity}'

echo "6. Calculating risk..."
curl -s -X POST $BASE_URL/pricing/risk \
  -H "Content-Type: application/json" \
  -d '{
    "isin": "US912828TEST",
    "as_of": "2024-01-15",
    "position_size": 5000000
  }' | jq '{dv01, duration}'

echo "7. Running EOD valuation..."
curl -s -X POST $BASE_URL/reports/eod \
  -H "Content-Type: application/json" \
  -d '{
    "portfolio_id": "TEST_PORTFOLIO",
    "as_of": "2024-01-15"
  }' | jq '{total_market_value, total_dv01}'

echo "8. Scenario analysis (+100bp)..."
curl -s -X POST $BASE_URL/reports/scenario \
  -H "Content-Type: application/json" \
  -d '{
    "portfolio_id": "TEST_PORTFOLIO",
    "as_of": "2024-01-15",
    "shift_type": "parallel",
    "magnitude_bp": 100
  }' | jq '{pnl: .total_pnl, pnl_pct: .pnl_percent}'

echo "Done!"
```

---

## Error Handling

### Common Errors

| Status | Meaning | Example |
|--------|---------|---------|
| 400 | Bad Request | Invalid date format |
| 404 | Not Found | Instrument doesn't exist |
| 409 | Conflict | Duplicate ISIN |
| 422 | Validation Error | Missing required field |
| 500 | Server Error | Database connection issue |

### Error Response Format

```json
{
  "detail": "Instrument US912828XG55 not found"
}
```

### Validation Error Format

```json
{
  "detail": [
    {
      "loc": ["body", "isin"],
      "msg": "String should have at least 12 characters",
      "type": "string_too_short"
    }
  ]
}
```

---

## Using API Keys (When Enabled)

If authentication is enabled:

```bash
# Include API key in header
curl -X GET http://localhost:8000/api/v1/instruments/ \
  -H "X-API-Key: your-api-key-here"

# Or as query parameter
curl "http://localhost:8000/api/v1/instruments/?api_key=your-api-key-here"
```

---

## Next Steps

- [Domain Concepts](./domain-concepts.md) - Understand fixed income
- [Developer Guide](./developer-guide.md) - Extend the platform
- [Architecture Overview](./architecture-overview.md) - System design
