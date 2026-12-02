CREATE TABLE IF NOT EXISTS products (
    id BIGINT PRIMARY KEY CHECK (id > 0),
    title TEXT NOT NULL,
    price NUMERIC NOT NULL CHECK (price >= 0 AND price < 'Infinity'::NUMERIC),
    stock BIGINT NOT NULL CHECK (stock >= 0)
);
