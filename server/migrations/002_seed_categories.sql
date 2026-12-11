INSERT INTO categories (name, is_essential) VALUES
    ('Food & Dining', TRUE),
    ('Rent/Mortgage', TRUE),
    ('Utilities', TRUE),
    ('Entertainment', FALSE),
    ('Shopping', FALSE),
    ('EMI/Loan', FALSE),
    ('Transportation', TRUE),
    ('Healthcare', TRUE),
    ('Others', FALSE)
ON CONFLICT (name) DO NOTHING;
