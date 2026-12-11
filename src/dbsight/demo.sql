-- dbsight demo database: a small e-commerce schema with realistic problems
-- planted on purpose, so every kind of finding shows up.

CREATE TABLE users (
    id INTEGER PRIMARY KEY,
    email VARCHAR(255) NOT NULL UNIQUE,
    name VARCHAR(120) NOT NULL,
    created_at TIMESTAMP NOT NULL
);

CREATE TABLE addresses (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    street VARCHAR(255) NOT NULL,
    city VARCHAR(120) NOT NULL,
    country CHAR(2) NOT NULL
);
CREATE INDEX ix_addresses_user_id ON addresses (user_id);

CREATE TABLE categories (
    id INTEGER PRIMARY KEY,
    parent_id INTEGER REFERENCES categories(id),
    name VARCHAR(120) NOT NULL
);
CREATE INDEX ix_categories_parent_id ON categories (parent_id);

CREATE TABLE suppliers (
    id INTEGER PRIMARY KEY,
    name VARCHAR(200) NOT NULL
);

CREATE TABLE products (
    id INTEGER PRIMARY KEY,
    sku VARCHAR(64) NOT NULL UNIQUE,
    name VARCHAR(200) NOT NULL,
    price NUMERIC(10, 2) NOT NULL,
    supplier_id INTEGER REFERENCES suppliers(id)
);
CREATE INDEX ix_products_supplier_id ON products (supplier_id);

CREATE TABLE product_categories (
    product_id INTEGER NOT NULL REFERENCES products(id),
    category_id INTEGER NOT NULL REFERENCES categories(id),
    PRIMARY KEY (product_id, category_id)
);
CREATE INDEX ix_product_categories_category_id ON product_categories (category_id);

CREATE TABLE product_images (
    id INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES products(id),
    url TEXT NOT NULL
);
CREATE INDEX ix_product_images_product_id ON product_images (product_id);

CREATE TABLE price_history (
    id INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES products(id),
    price NUMERIC(10, 2) NOT NULL,
    valid_from TIMESTAMP NOT NULL
);
CREATE INDEX ix_price_history_product_id ON price_history (product_id);

CREATE TABLE warehouses (
    id INTEGER PRIMARY KEY,
    name VARCHAR(120) NOT NULL,
    city VARCHAR(120)
);

CREATE TABLE inventory (
    product_id INTEGER NOT NULL REFERENCES products(id),
    warehouse_id INTEGER NOT NULL REFERENCES warehouses(id),  -- no index!
    quantity INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (product_id, warehouse_id)
);

CREATE TABLE orders (
    id BIGINT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    shipping_address_id INTEGER REFERENCES addresses(id),  -- no index!
    status VARCHAR(20) NOT NULL,
    total NUMERIC(12, 2) NOT NULL,
    created_at TIMESTAMP NOT NULL
);
-- Redundant: ix_orders_user_status already starts with user_id.
CREATE INDEX ix_orders_user ON orders (user_id);
CREATE INDEX ix_orders_user_status ON orders (user_id, status);

CREATE TABLE order_items (
    id INTEGER PRIMARY KEY,
    order_id BIGINT NOT NULL REFERENCES orders(id),     -- no index!
    product_id INTEGER NOT NULL REFERENCES products(id), -- no index!
    quantity INTEGER NOT NULL,
    unit_price NUMERIC(10, 2) NOT NULL
);

CREATE TABLE payments (
    id INTEGER PRIMARY KEY,
    order_id VARCHAR(20) NOT NULL REFERENCES orders(id), -- type mismatch: text vs BIGINT
    method VARCHAR(30) NOT NULL,
    amount NUMERIC(12, 2) NOT NULL,
    paid_at TIMESTAMP
);
CREATE INDEX ix_payments_order_id ON payments (order_id);

CREATE TABLE shipments (
    id INTEGER PRIMARY KEY,
    order_id BIGINT NOT NULL REFERENCES orders(id),
    warehouse_id INTEGER REFERENCES warehouses(id),
    carrier VARCHAR(60),
    tracking_code VARCHAR(80)
);
CREATE INDEX ix_shipments_warehouse_id ON shipments (warehouse_id);
CREATE INDEX ix_shipments_order_id ON shipments (order_id);

CREATE TABLE reviews (
    id INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES products(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    rating SMALLINT NOT NULL,
    body TEXT
);
CREATE INDEX ix_reviews_user_id ON reviews (user_id);
CREATE INDEX ix_reviews_product_id ON reviews (product_id);

CREATE TABLE carts (
    id INTEGER PRIMARY KEY,
    user_id INTEGER REFERENCES users(id),  -- no index!
    updated_at TIMESTAMP
);

CREATE TABLE cart_items (
    cart_id INTEGER NOT NULL REFERENCES carts(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    quantity INTEGER NOT NULL,
    PRIMARY KEY (cart_id, product_id)
);
CREATE INDEX ix_cart_items_product_id ON cart_items (product_id);

CREATE TABLE coupons (
    id INTEGER PRIMARY KEY,
    code VARCHAR(40) NOT NULL UNIQUE,
    discount_pct SMALLINT NOT NULL
);

CREATE TABLE order_coupons (
    order_id BIGINT NOT NULL REFERENCES orders(id),
    coupon_id INTEGER NOT NULL REFERENCES coupons(id),
    PRIMARY KEY (order_id, coupon_id)
);
CREATE INDEX ix_order_coupons_coupon_id ON order_coupons (coupon_id);

-- Wishlists were added in a hurry: relations exist only by naming convention.
CREATE TABLE wishlists (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL,
    product_id INTEGER NOT NULL,
    added_at TIMESTAMP
);

-- HR module living in the same database: a separate island with a cycle.
CREATE TABLE departments (
    id INTEGER PRIMARY KEY,
    name VARCHAR(120) NOT NULL,
    manager_id INTEGER REFERENCES employees(id)
);
CREATE INDEX ix_departments_manager_id ON departments (manager_id);

CREATE TABLE employees (
    id INTEGER PRIMARY KEY,
    name VARCHAR(120) NOT NULL,
    department_id INTEGER REFERENCES departments(id)
);
CREATE INDEX ix_employees_department_id ON employees (department_id);

-- Leftovers nobody remembers.
CREATE TABLE audit_log (
    happened_at TIMESTAMP NOT NULL,
    actor VARCHAR(120),
    action VARCHAR(60) NOT NULL,
    payload TEXT
);

CREATE TABLE legacy_newsletter_2019 (
    id INTEGER PRIMARY KEY,
    email VARCHAR(255),
    subscribed BOOLEAN
);

CREATE TABLE import_tmp (
    line TEXT
);

CREATE TABLE feature_flags (
    key VARCHAR(80) PRIMARY KEY,
    enabled BOOLEAN NOT NULL DEFAULT 0
);

-- Views show up as their own nodes, linked to what they read. The second one reads the first.
CREATE VIEW order_totals AS
SELECT o.id AS order_id, o.user_id, u.email, SUM(oi.quantity * oi.unit_price) AS items_total
FROM orders o
JOIN users u ON u.id = o.user_id
JOIN order_items oi ON oi.order_id = o.id
GROUP BY o.id, o.user_id, u.email;

CREATE VIEW top_customers AS
SELECT user_id, email, COUNT(*) AS orders, SUM(items_total) AS spent
FROM order_totals
GROUP BY user_id, email
ORDER BY spent DESC
LIMIT 100;
