from sqlalchemy import BigInteger, String, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Refund(Base):
    __tablename__ = "refund"
    __table_args__ = (
        UniqueConstraint("request_no", name="refund_request_no_uk"),
        {"schema": "business"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    request_no: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False)

