
CREATE TABLE customers (
    id BIGINT PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    created_at TIMESTAMP NOT NULL
);

CREATE TABLE orders (
    id BIGINT PRIMARY KEY,
    customer_id BIGINT NOT NULL REFERENCES customers(id),
    status VARCHAR(20) NOT NULL,
    total_amount NUMERIC(10,2) NOT NULL,
    created_at TIMESTAMP NOT NULL
);

-- Generate 10,000 customers
INSERT INTO customers
SELECT
    id,
    'Customer ' || id,
    'customer' || id || '@example.com',
    NOW() - (id % 1000) * INTERVAL '1 day'
FROM generate_series(1, 10000) AS id;

-- Generate 500,000 orders with a skewed status distribution
INSERT INTO orders
SELECT
    id,
    (id % 10000) + 1,
    CASE
        WHEN id % 100 < 2 THEN 'PENDING'
        WHEN id % 100 < 10 THEN 'PROCESSING'
        WHEN id % 100 < 30 THEN 'SHIPPED'
        ELSE 'DELIVERED'
    END,
    (100 + random() * 900)::NUMERIC(10,2),
    NOW() - (id % 365) * INTERVAL '1 day'
FROM generate_series(1, 500000) AS id;

ANALYZE customers;
ANALYZE orders;
