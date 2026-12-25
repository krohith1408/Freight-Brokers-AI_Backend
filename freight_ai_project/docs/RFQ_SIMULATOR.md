# RFQ email simulator

Ten synthetic `.eml` messages are stored in `samples/rfq_simulator/`. They use `.example.test` customer addresses and are marked `[SIMULATED]`; the script never contacts IMAP or sends mail.

The samples were imported into the configured local PostgreSQL database as `SIMULATOR` source records. Each row is `PENDING_REVIEW`, has an attached source `EmailRecord`, extracted customer/load fields, and a calculated quote breakdown. The script uses a stable simulator account, folder, and UID per file, so running it again skips existing rows instead of duplicating them.

Simulator records can be reviewed and previewed, but the send-quote endpoint blocks them from sending mail to the synthetic addresses.

### One-recipient quote delivery test

`samples/rfq_simulator/rfq-quote-delivery-test.eml` is a complete, separately tagged test RFQ using a lane with persisted master pricing and the requested test recipient. It does not participate in normal mailbox polling. Create its persisted calculation without sending:

```bash
python3 scripts/create_quote_test_simulator.py
```

To explicitly deliver this one test quote through configured SMTP:

```bash
python3 scripts/create_quote_test_simulator.py --send
```

The command refuses to send if the saved calculation is incomplete and skips delivery if it was already sent. The API continues to block simulator sends; this opt-in CLI path is restricted to this test message and its configured recipient.

From the project root:

```bash
# Check all ten sample emails classify and extract as RFQs; no database writes
python3 scripts/seed_sample_rfqs.py --validate-only

# Regenerate the sample files only
python3 scripts/seed_sample_rfqs.py --generate-only

# Import missing simulator samples into DATABASE_URL
python3 scripts/seed_sample_rfqs.py
```

The import requires the configured database to be reachable and migrations applied with `python3 -m alembic upgrade head`.

Filter them in the RFQ API or dashboard with `source_type=SIMULATOR`:

```bash
curl 'http://localhost:8000/api/v1/rfq?source_type=SIMULATOR&status=PENDING_REVIEW'
curl -H "X-API-Key: $API_KEY" \
  'http://localhost:8000/api/v1/rfq/dashboard?period=day&source_type=SIMULATOR'
```
