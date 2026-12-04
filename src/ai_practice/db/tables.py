from sqlalchemy import BigInteger, CheckConstraint, Column, MetaData, Numeric, Table, Text

metadata = MetaData()
products_table = Table(
    "products",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=False),
    Column("title", Text, nullable=False),
    Column("price", Numeric, nullable=False),
    Column("stock", BigInteger, nullable=False),
    Column("category", Text, nullable=True),
    CheckConstraint("id > 0", name="products_id_check"),
    CheckConstraint("price >= 0 AND price < 'Infinity'::NUMERIC", name="products_price_check"),
    CheckConstraint("stock >= 0", name="products_stock_check"),
)
