-- Schema of a Bridle Backend v0.1 SQLite database, created by Base.metadata.create_all
-- at commit 6640a7e (origin/main before Alembic). Used by tests/test_migrations.py
-- to prove the initial migration adopts an existing v0.1 database. Do not edit.

CREATE TABLE contract_events (
	id VARCHAR(32) NOT NULL, 
	ledger INTEGER NOT NULL, 
	event_type VARCHAR(64) NOT NULL, 
	topic VARCHAR(256) NOT NULL, 
	data TEXT NOT NULL, 
	ingested_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE sync_cursor (
	id VARCHAR(16) NOT NULL, 
	last_ledger INTEGER NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE transactions (
	id VARCHAR(32) NOT NULL, 
	agent VARCHAR(64), 
	destination VARCHAR(64) NOT NULL, 
	token VARCHAR(64) NOT NULL, 
	amount FLOAT NOT NULL, 
	status VARCHAR(8) NOT NULL, 
	rejection_reason VARCHAR(27), 
	detail TEXT, 
	payment_tx_hash VARCHAR(64), 
	contract_tx_hash VARCHAR(64), 
	source VARCHAR(16) NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);
CREATE INDEX ix_contract_events_event_type ON contract_events (event_type);
CREATE INDEX ix_contract_events_ledger ON contract_events (ledger);
CREATE INDEX ix_transactions_agent ON transactions (agent);
CREATE INDEX ix_transactions_created_at ON transactions (created_at);
CREATE INDEX ix_transactions_destination ON transactions (destination);
CREATE INDEX ix_transactions_destination_created_at ON transactions (destination, created_at);
CREATE INDEX ix_transactions_status ON transactions (status);
CREATE INDEX ix_transactions_status_created_at ON transactions (status, created_at);
CREATE INDEX ix_transactions_token ON transactions (token);
