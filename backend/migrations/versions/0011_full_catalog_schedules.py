"""Full catalog plans, run completeness and branch publication observations.

Revision ID: 0011
Revises: 0010
"""

from alembic import op
import sqlalchemy as sa

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_producto_unidad_contenido_activo", "producto", ["unidad_medida", "contenido_neto", "activo"])
    with op.batch_alter_table("scraping_schedule") as batch:
        batch.drop_constraint("uq_scraping_schedule_source", type_="unique")
        batch.drop_constraint("ck_scraping_schedule_timeout", type_="check")
        batch.add_column(sa.Column("mode", sa.String(32), nullable=False, server_default="search"))
        batch.add_column(sa.Column("page_size", sa.Integer(), nullable=False, server_default="50"))
        batch.add_column(sa.Column("max_pages", sa.Integer(), nullable=False, server_default="100"))
        batch.add_column(sa.Column("max_products_per_run", sa.Integer(), nullable=False, server_default="5000"))
        batch.create_unique_constraint("uq_scraping_schedule_source_mode", ["scraping_source_id", "mode"])
        batch.create_check_constraint("ck_scraping_schedule_timeout", "timeout_seconds BETWEEN 1 AND 7200")
    with op.batch_alter_table("scraping_run") as batch:
        batch.drop_constraint("ck_scraping_run_estado_valido", type_="check")
        batch.add_column(sa.Column("mode", sa.String(32), nullable=False, server_default="search"))
        batch.add_column(sa.Column("complete", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch.create_check_constraint("ck_scraping_run_estado_valido", "estado IN ('pending', 'running', 'succeeded', 'partial', 'failed')")
    with op.batch_alter_table("scheduled_refresh_execution") as batch:
        batch.drop_constraint("ck_scheduled_refresh_execution_status", type_="check")
        batch.create_check_constraint("ck_scheduled_refresh_execution_status", "status IN ('running', 'succeeded', 'partial', 'failed')")
    op.create_table(
        "publication_observation",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("scraping_run_id", sa.Uuid(), sa.ForeignKey("scraping_run.id"), nullable=False),
        sa.Column("scraping_source_id", sa.Uuid(), sa.ForeignKey("scraping_source.id"), nullable=False),
        sa.Column("branch_id", sa.Uuid(), sa.ForeignKey("sucursal.id"), nullable=False),
        sa.Column("external_code", sa.String(255), nullable=False),
        sa.Column("available", sa.Boolean(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("scraping_run_id", "branch_id", "external_code", name="uq_publication_observation_run_branch_code"),
    )
    op.create_index("ix_publication_observation_source_branch_code", "publication_observation", ["scraping_source_id", "branch_id", "external_code"])
    op.create_table(
        "publication_availability",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("scraping_source_id", sa.Uuid(), sa.ForeignKey("scraping_source.id"), nullable=False),
        sa.Column("branch_id", sa.Uuid(), sa.ForeignKey("sucursal.id"), nullable=False),
        sa.Column("external_code", sa.String(255), nullable=False),
        sa.Column("available", sa.Boolean(), nullable=False),
        sa.Column("last_seen_run_id", sa.Uuid(), sa.ForeignKey("scraping_run.id"), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("scraping_source_id", "branch_id", "external_code", name="uq_publication_availability_source_branch_code"),
    )
    op.create_index("ix_publication_availability_source_branch", "publication_availability", ["scraping_source_id", "branch_id"])


def downgrade() -> None:
    op.drop_index("ix_producto_unidad_contenido_activo", table_name="producto")
    op.drop_index("ix_publication_availability_source_branch", table_name="publication_availability")
    op.drop_table("publication_availability")
    op.drop_index("ix_publication_observation_source_branch_code", table_name="publication_observation")
    op.drop_table("publication_observation")
    with op.batch_alter_table("scheduled_refresh_execution") as batch:
        batch.drop_constraint("ck_scheduled_refresh_execution_status", type_="check")
        batch.create_check_constraint("ck_scheduled_refresh_execution_status", "status IN ('running', 'succeeded', 'failed')")
    with op.batch_alter_table("scraping_run") as batch:
        batch.drop_constraint("ck_scraping_run_estado_valido", type_="check")
        batch.drop_column("complete")
        batch.drop_column("mode")
        batch.create_check_constraint("ck_scraping_run_estado_valido", "estado IN ('pending', 'running', 'succeeded', 'failed')")
    with op.batch_alter_table("scraping_schedule") as batch:
        batch.drop_constraint("uq_scraping_schedule_source_mode", type_="unique")
        batch.drop_constraint("ck_scraping_schedule_timeout", type_="check")
        batch.drop_column("max_products_per_run")
        batch.drop_column("max_pages")
        batch.drop_column("page_size")
        batch.drop_column("mode")
        batch.create_unique_constraint("uq_scraping_schedule_source", ["scraping_source_id"])
        batch.create_check_constraint("ck_scraping_schedule_timeout", "timeout_seconds BETWEEN 1 AND 300")
