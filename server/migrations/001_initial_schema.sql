-- Initial FinTracker schema. SERIAL creates one owned sequence for each ID.
CREATE TABLE users (
    user_id SERIAL PRIMARY KEY,
    name VARCHAR(50),
    email VARCHAR(100) UNIQUE,
    passhash TEXT
);

CREATE TABLE accounts (
    account_id SERIAL PRIMARY KEY,
    user_id INT REFERENCES users(user_id),
    name VARCHAR(40),
    balance DECIMAL(15, 2)
);

CREATE TABLE categories (
    category_id SERIAL PRIMARY KEY,
    name VARCHAR(60) UNIQUE,
    is_essential BOOLEAN
);

CREATE TABLE transactions (
    transaction_id SERIAL PRIMARY KEY,
    user_id INT REFERENCES users(user_id),
    account_id INT REFERENCES accounts(account_id),
    category_id INT REFERENCES categories(category_id),
    amount DECIMAL(15, 2),
    time_details TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX idx_transactions_user_id
    ON transactions USING BTREE (user_id);

CREATE INDEX idx_transactions_time
    ON transactions USING BTREE (time_details DESC);
