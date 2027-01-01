-- Who may do what. An administrator runs this once in a new, empty database (running it again is fine).
-- Nobody has a password: the server lets each role in only for its own system user.
DO $$
DECLARE role text;
BEGIN
  FOREACH role IN ARRAY ARRAY['ledger_owner', 'ledger_app', 'ledger_backup'] LOOP
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = role) THEN
      EXECUTE format('CREATE ROLE %I LOGIN', role);
    END IF;
  END LOOP;

  EXECUTE format('REVOKE ALL ON DATABASE %I FROM PUBLIC', current_database());
  EXECUTE format('GRANT CONNECT ON DATABASE %I TO ledger_owner, ledger_app, ledger_backup', current_database());
END $$;

-- ledger_owner: changes the tables, used only while deploying.
ALTER SCHEMA public OWNER TO ledger_owner;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO ledger_app, ledger_backup;
ALTER ROLE ledger_owner SET lock_timeout = '5s';

-- ledger_app: the running app. Reads and writes rows, one person's entries at a time.
ALTER ROLE ledger_app SET statement_timeout = '5s';
ALTER ROLE ledger_app SET idle_in_transaction_session_timeout = '10s';

-- ledger_backup: reads everything, writes nothing.
ALTER ROLE ledger_backup BYPASSRLS;
ALTER ROLE ledger_backup SET default_transaction_read_only = on;
GRANT pg_read_all_data TO ledger_backup;
