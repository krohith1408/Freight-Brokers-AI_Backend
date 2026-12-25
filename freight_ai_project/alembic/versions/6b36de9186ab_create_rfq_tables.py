"""create_rfq_tables

Revision ID: 6b36de9186ab
Revises: 
Create Date: 2026-11-18 22:02:25.282017

"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '6b36de9186ab'
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()
    is_pg = conn.dialect.name == 'postgresql'
    guid_type = postgresql.UUID(as_uuid=False) if is_pg else sa.String(36)

    # 1. Create rfq_documents table if not exists
    if 'rfq_documents' not in existing_tables:
        op.create_table(
            'rfq_documents',
            sa.Column('id', guid_type, nullable=False),
            sa.Column('original_filename', sa.String(length=255), nullable=False),
            sa.Column('stored_path', sa.String(length=512), nullable=False),
            sa.Column('file_size_bytes', sa.Integer(), nullable=False),
            sa.Column('mime_type', sa.String(length=100), nullable=True),
            sa.Column('file_hash_sha256', sa.String(length=64), nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint('id')
        )
        op.create_index('idx_rfq_documents_id', 'rfq_documents', ['id'], unique=False)
        op.create_index('idx_rfq_documents_file_hash', 'rfq_documents', ['file_hash_sha256'], unique=False)

    # 2. Create rfq_records table if not exists
    if 'rfq_records' not in existing_tables:
        op.create_table(
            'rfq_records',
            sa.Column('id', guid_type, nullable=False),
            sa.Column('document_id', guid_type, nullable=True),
            sa.Column('source_type', sa.String(length=50), nullable=False, server_default='MANUAL_UPLOAD'),
            sa.Column('is_rfq', sa.Boolean(), nullable=False, server_default=sa.text('true')),
            sa.Column('rfq_classification', sa.String(length=100), nullable=False, server_default='SPOT_QUOTE'),
            sa.Column('confidence_score', sa.Float(), nullable=False, server_default='1.0'),

            # Customer Details
            sa.Column('customer_name', sa.String(length=255), nullable=True),
            sa.Column('phone_number', sa.String(length=50), nullable=True),
            sa.Column('customer_phone', sa.String(length=50), nullable=True),
            sa.Column('customer_email', sa.String(length=255), nullable=True),
            sa.Column('customer_company', sa.String(length=255), nullable=True),

            # Location From Address (Origin)
            sa.Column('from_address', sa.String(length=500), nullable=True),
            sa.Column('origin_city', sa.String(length=100), nullable=True),
            sa.Column('origin_state', sa.String(length=50), nullable=True),
            sa.Column('origin_zip', sa.String(length=20), nullable=True),
            sa.Column('origin_raw', sa.String(length=255), nullable=True),

            # Location To Address (Destination)
            sa.Column('to_address', sa.String(length=500), nullable=True),
            sa.Column('destination_city', sa.String(length=100), nullable=True),
            sa.Column('destination_state', sa.String(length=50), nullable=True),
            sa.Column('destination_zip', sa.String(length=20), nullable=True),
            sa.Column('destination_raw', sa.String(length=255), nullable=True),

            # Schedule & Dates
            sa.Column('pickup_date', sa.String(length=50), nullable=True),
            sa.Column('pickup_time_window', sa.String(length=100), nullable=True),
            sa.Column('delivery_date', sa.String(length=50), nullable=True),
            sa.Column('delivery_time_window', sa.String(length=100), nullable=True),

            # Equipment & Item Transport
            sa.Column('equipment_type', sa.String(length=100), nullable=True),
            sa.Column('item_transport', sa.String(length=255), nullable=True),
            sa.Column('commodity', sa.String(length=255), nullable=True),
            sa.Column('weight', sa.Float(), nullable=True),
            sa.Column('weight_lbs', sa.Float(), nullable=True),
            sa.Column('pallet_count', sa.Integer(), nullable=True),
            sa.Column('dimensions', sa.String(length=100), nullable=True),
            sa.Column('special_requirements', sa.JSON(), nullable=False),

            # Audit & Verification
            sa.Column('missing_fields', sa.JSON(), nullable=False),
            sa.Column('evidence_map', sa.JSON(), nullable=False),
            sa.Column('raw_text', sa.Text(), nullable=True),

            # Status & Quoting
            sa.Column('status', sa.String(length=50), nullable=False, server_default='PENDING_REVIEW'),
            sa.Column('draft_quote_amount', sa.Float(), nullable=True),
            sa.Column('quote_currency', sa.String(length=10), nullable=False, server_default='USD'),
            sa.Column('broker_notes', sa.Text(), nullable=True),

            # Timestamps
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.Column('updated_at', sa.DateTime(), nullable=False),

            # Constraints
            sa.ForeignKeyConstraint(['document_id'], ['rfq_documents.id'], ondelete='SET NULL'),
            sa.PrimaryKeyConstraint('id')
        )
        op.create_index('idx_rfq_records_id', 'rfq_records', ['id'], unique=False)
        op.create_index('idx_rfq_records_document_id', 'rfq_records', ['document_id'], unique=False)
        op.create_index('idx_rfq_records_phone_number', 'rfq_records', ['phone_number'], unique=False)
        op.create_index('idx_rfq_records_customer_email', 'rfq_records', ['customer_email'], unique=False)
        op.create_index('idx_rfq_records_status', 'rfq_records', ['status'], unique=False)


def downgrade() -> None:
    op.drop_table('rfq_records')
    op.drop_table('rfq_documents')
