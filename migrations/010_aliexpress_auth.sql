-- AliExpress Open Platform (DS) authorisation. Connection only: no orders, payments or costs.
-- One connection per Seller Ledger store. Tokens are Fernet-encrypted (TOKEN_ENCRYPTION_KEY).
CREATE TABLE IF NOT EXISTS aliexpress_connections (
    store_id INTEGER PRIMARY KEY REFERENCES demo_stores(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id),          -- who authorised it
    status TEXT NOT NULL CHECK(status IN ('pending','connected','error')),
    access_token BLOB,
    refresh_token BLOB,
    access_expires TEXT,
    refresh_expires TEXT,
    refreshable INTEGER NOT NULL DEFAULT 0,                 -- refresh_expires_in > 0 per AliExpress docs
    ae_user_nick TEXT,
    ae_seller_id TEXT,
    ae_account_platform TEXT,
    verified_at TEXT,
    last_error TEXT,
    connected_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    refresh_lock_until TEXT                                 -- lease so only one refresh runs at a time
);
-- Single-use OAuth state. Only a SHA-256 hash of the state is stored.
CREATE TABLE IF NOT EXISTS aliexpress_oauth_states (
    state_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    store_id INTEGER NOT NULL REFERENCES demo_stores(id) ON DELETE CASCADE,
    session_hash TEXT NOT NULL,
    return_to TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at TEXT
);
