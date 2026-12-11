-- Small schema that runs unchanged on PostgreSQL and MySQL/MariaDB.
-- Used by tests/test_live_databases.py (statements are split on semicolons,
-- so never put one inside a comment or string).
CREATE TABLE users (
    id INTEGER NOT NULL,
    email VARCHAR(255) NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_users_email UNIQUE (email)
);
CREATE TABLE products (
    id INTEGER NOT NULL,
    name VARCHAR(200) NOT NULL,
    PRIMARY KEY (id)
);
CREATE TABLE orders (
    id BIGINT NOT NULL,
    user_id INTEGER NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_orders_user FOREIGN KEY (user_id) REFERENCES users (id)
);
CREATE TABLE order_items (
    id INTEGER NOT NULL,
    order_id BIGINT NOT NULL,
    product_id INTEGER NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_items_order FOREIGN KEY (order_id) REFERENCES orders (id),
    CONSTRAINT fk_items_product FOREIGN KEY (product_id) REFERENCES products (id)
);
CREATE INDEX ix_products_name ON products (name);
CREATE TABLE wishlists (
    id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    PRIMARY KEY (id)
);
CREATE TABLE audit_log (
    action VARCHAR(60) NOT NULL
);
CREATE TABLE departments (
    id INTEGER NOT NULL,
    manager_id INTEGER,
    PRIMARY KEY (id)
);
CREATE TABLE employees (
    id INTEGER NOT NULL,
    department_id INTEGER,
    PRIMARY KEY (id),
    CONSTRAINT fk_emp_dept FOREIGN KEY (department_id) REFERENCES departments (id)
);
ALTER TABLE departments ADD CONSTRAINT fk_dept_manager FOREIGN KEY (manager_id) REFERENCES employees (id);
