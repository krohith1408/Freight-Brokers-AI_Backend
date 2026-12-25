# Local RFQ email extraction

This feature lives in `email_extractor/` and reuses the existing FastAPI app,
API-key guard, SQLAlchemy session, tenant configuration, and `rfq_records`
table. Suggestions are stored in `nlp_extraction_drafts` and remain
unconfirmed until the broker confirms the current review version.

## Supported extraction

Rule set `freight-email-rules-1.0.0` classifies English mail using combinations
of quote and shipment cues. It extracts explicitly labelled pickup/delivery
locations, a contextual `from X to Y` lane, weight in lb/kg, and dictionary
equipment names (reefer, dry van, flatbed, step deck). Evidence offsets refer
to the preserved body text and are checked against the quoted substring.
Conflicts, missing fields, equipment negation/alternatives, unclear
classification, and unprocessed attachments are returned as review issues.
City/address interpretation, dates, contacts, quantities, multiple-load
splitting, and broad natural-language understanding are not implemented yet.

The blank spaCy English pipeline and PhraseMatcher are loaded once per worker
when spaCy is installed. The deterministic regex rules have a fallback if a
minimal environment has not installed spaCy yet. No runtime model download,
network lookup, quote calculation, routing, booking, or send action occurs.

## Endpoints

All routes require the existing `X-API-Key` header and a configured
`MAPS_TENANT_ID`.

- `POST /api/rfqs` JSON `{ "subject": "Rate request", "body_text": "..." }`
- `POST /api/rfqs/upload-email` multipart field `file` (`.eml` only)
- `GET /api/rfqs/{rfq_id}` and `GET /api/rfqs/{rfq_id}/extractions/{extraction_id}`
- `POST /api/rfqs/{rfq_id}/extract-nlp`
- `PATCH /api/rfqs/{rfq_id}/review` with `expected_version` and `corrections`
- `POST /api/rfqs/{rfq_id}/confirm` with `reviewed_version`

Configure `MAX_EMAIL_UPLOAD_BYTES` (default 5 MiB) and
`MAX_EMAIL_TEXT_CHARACTERS` (default 100,000). The uploaded original `.eml`
is retained in the extraction record; attachment bytes are never executed
or processed, and their metadata is preserved with an explicit warning.

The existing project uses `Base.metadata.create_all()` for local table setup;
the two NLP tables are registered when `app.main` imports this feature router.
For managed installations, add these tables through the project's normal
Alembic workflow before deploying.
