"""Create the products table or adopt the existing Docker table."""

from alembic import op
import sqlalchemy as sa

revision = "0001_products"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "products",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=False),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("price", sa.Numeric, nullable=False),
        sa.Column("stock", sa.BigInteger, nullable=False),
        sa.CheckConstraint("id > 0", name="products_id_check"),
        sa.CheckConstraint("price >= 0 AND price < 'Infinity'::NUMERIC", name="products_price_check"),
        sa.CheckConstraint("stock >= 0", name="products_stock_check"),
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_table("products")
