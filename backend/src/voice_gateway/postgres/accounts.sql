CREATE SCHEMA accounts;
CREATE TABLE accounts.bootstrap (singleton BOOLEAN PRIMARY KEY CHECK (singleton));
CREATE TABLE accounts.users (login TEXT PRIMARY KEY, password_hash TEXT);
CREATE TABLE accounts.spaces (space_id TEXT PRIMARY KEY, vault TEXT NOT NULL UNIQUE);
CREATE TABLE accounts.members (
    login TEXT REFERENCES accounts.users, space_id TEXT REFERENCES accounts.spaces,
    role TEXT NOT NULL CHECK (role IN ('owner', 'member')), PRIMARY KEY(login, space_id));
CREATE TABLE accounts.devices (
    device_id TEXT PRIMARY KEY, login TEXT NOT NULL, space_id TEXT NOT NULL,
    salt BYTEA, token_hash BYTEA, enabled BOOLEAN NOT NULL DEFAULT TRUE,
    CHECK ((salt IS NULL) = (token_hash IS NULL)),
    FOREIGN KEY(login, space_id) REFERENCES accounts.members);
CREATE TABLE accounts.sessions (
    id UUID PRIMARY KEY, device_id TEXT NOT NULL REFERENCES accounts.devices,
    salt BYTEA NOT NULL, token_hash BYTEA NOT NULL, expires_at TIMESTAMPTZ NOT NULL);
CREATE INDEX sessions_device ON accounts.sessions(device_id);
GRANT USAGE ON SCHEMA accounts TO backend;
GRANT SELECT, INSERT ON accounts.bootstrap, accounts.spaces, accounts.members TO backend;
GRANT SELECT, INSERT, UPDATE ON accounts.users, accounts.devices TO backend;
GRANT SELECT, INSERT, DELETE ON accounts.sessions TO backend;
