"""Store the category supplied by product ingestion."""

import sqlalchemy as sa
from alembic import op

revision = "0002_product_category"
down_revision = "0001_products"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("products", sa.Column("category", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("products", "category")
