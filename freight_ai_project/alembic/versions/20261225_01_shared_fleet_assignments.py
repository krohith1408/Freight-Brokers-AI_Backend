"""Add logistics companies, truck type directory, and fleet assignments."""
from alembic import op
import sqlalchemy as sa


revision = "20261225_01"
down_revision = "20261125_01"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "logistics_companies" not in tables:
        op.create_table(
            "logistics_companies",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("name", sa.String(255), nullable=False),
            sa.Column("registration_no", sa.String(100), nullable=True, unique=True),
            sa.Column("contact_name", sa.String(255)), sa.Column("email", sa.String(255)),
            sa.Column("phone", sa.String(50)), sa.Column("address", sa.String(500)),
            sa.Column("status", sa.String(32), nullable=False, server_default="ONBOARDING"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_logistics_companies_id", "logistics_companies", ["id"])
        op.create_index("ix_logistics_companies_name", "logistics_companies", ["name"])
        op.create_index("ix_logistics_companies_status", "logistics_companies", ["status"])

    if "truck_types" not in tables:
        op.create_table(
            "truck_types",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("code", sa.String(64), nullable=False, unique=True),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("body_type", sa.String(64), nullable=False),
            sa.Column("wheel_count", sa.Integer()), sa.Column("axle_count", sa.Integer()),
            sa.Column("default_max_weight_kg", sa.Float()), sa.Column("default_max_volume_m3", sa.Float()),
            sa.Column("description", sa.Text()),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_truck_types_id", "truck_types", ["id"])
        op.create_index("ix_truck_types_code", "truck_types", ["code"])

    # No earlier revision creates the shared-truck base tables, so create them on a fresh database.
    if "trucks" not in tables:
        from app.database import Base
        from app.models import shared_truck  # noqa: F401  (registers the tables)

        Base.metadata.create_all(bind)
        return

    truck_columns = {col["name"] for col in inspector.get_columns("trucks")}
    if "logistics_company_id" not in truck_columns:
        op.add_column("trucks", sa.Column("logistics_company_id", sa.String(36), nullable=True))
        op.create_foreign_key("fk_trucks_logistics_company_id", "trucks", "logistics_companies", ["logistics_company_id"], ["id"], ondelete="RESTRICT")
        op.create_index("ix_trucks_logistics_company_id", "trucks", ["logistics_company_id"])
    if "truck_type_id" not in truck_columns:
        op.add_column("trucks", sa.Column("truck_type_id", sa.String(36), nullable=True))
        op.create_foreign_key("fk_trucks_truck_type_id", "trucks", "truck_types", ["truck_type_id"], ["id"], ondelete="SET NULL")
        op.create_index("ix_trucks_truck_type_id", "trucks", ["truck_type_id"])
    if "lifecycle_status" not in truck_columns:
        op.add_column("trucks", sa.Column("lifecycle_status", sa.String(32), nullable=False, server_default="ONBOARDING"))
        op.create_index("ix_trucks_lifecycle_status", "trucks", ["lifecycle_status"])

    if "truck_driver_assignments" not in tables:
        op.create_table(
            "truck_driver_assignments",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("truck_id", sa.String(36), sa.ForeignKey("trucks.id", ondelete="CASCADE"), nullable=False),
            sa.Column("driver_id", sa.String(36), sa.ForeignKey("drivers.id", ondelete="CASCADE"), nullable=False),
            sa.Column("status", sa.String(24), nullable=False, server_default="ACTIVE"),
            sa.Column("assigned_at", sa.DateTime(), nullable=False), sa.Column("ended_at", sa.DateTime()),
        )
        op.create_index("ix_truck_driver_assignments_id", "truck_driver_assignments", ["id"])
        op.create_index("ix_truck_driver_assignments_truck_id", "truck_driver_assignments", ["truck_id"])
        op.create_index("ix_truck_driver_assignments_driver_id", "truck_driver_assignments", ["driver_id"])
        op.create_index("ix_truck_driver_assignments_status", "truck_driver_assignments", ["status"])

    if "truck_customer_assignments" not in tables:
        op.create_table(
            "truck_customer_assignments",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("truck_id", sa.String(36), sa.ForeignKey("trucks.id", ondelete="CASCADE"), nullable=False),
            sa.Column("customer_id", sa.String(36), sa.ForeignKey("shared_customers.id", ondelete="CASCADE"), nullable=False),
            sa.Column("booking_id", sa.String(36), sa.ForeignKey("bookings.id", ondelete="CASCADE"), nullable=False, unique=True),
            sa.Column("status", sa.String(24), nullable=False, server_default="ACTIVE"),
            sa.Column("assigned_at", sa.DateTime(), nullable=False), sa.Column("ended_at", sa.DateTime()),
        )
        op.create_index("ix_truck_customer_assignments_id", "truck_customer_assignments", ["id"])
        op.create_index("ix_truck_customer_assignments_truck_id", "truck_customer_assignments", ["truck_id"])
        op.create_index("ix_truck_customer_assignments_customer_id", "truck_customer_assignments", ["customer_id"])
        op.create_index("ix_truck_customer_assignments_booking_id", "truck_customer_assignments", ["booking_id"])
        op.create_index("ix_truck_customer_assignments_status", "truck_customer_assignments", ["status"])


def downgrade():
    op.drop_table("truck_customer_assignments")
    op.drop_table("truck_driver_assignments")
    op.drop_index("ix_trucks_lifecycle_status", table_name="trucks")
    op.drop_index("ix_trucks_truck_type_id", table_name="trucks")
    op.drop_constraint("fk_trucks_truck_type_id", "trucks", type_="foreignkey")
    op.drop_column("trucks", "truck_type_id")
    op.drop_index("ix_trucks_logistics_company_id", table_name="trucks")
    op.drop_constraint("fk_trucks_logistics_company_id", "trucks", type_="foreignkey")
    op.drop_column("trucks", "logistics_company_id")
    op.drop_column("trucks", "lifecycle_status")
    op.drop_table("truck_types")
    op.drop_table("logistics_companies")
