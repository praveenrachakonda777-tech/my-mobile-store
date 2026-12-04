from datetime import datetime

from sqlalchemy import Column, Integer, String, Float, DateTime, ForeignKey
from sqlalchemy.orm import relationship

from database import Base


class Phone(Base):
    __tablename__ = "phones"

    id = Column(Integer, primary_key=True, index=True)
    brand = Column(String(50), nullable=False, index=True)
    model_name = Column(String(100), nullable=False)
    color = Column(String(40), default="")
    ram_gb = Column(Integer, nullable=False)
    rom_gb = Column(Integer, nullable=False)
    cost_price = Column(Float, default=0)
    selling_price = Column(Float, nullable=False)
    stock = Column(Integer, default=0)
    date_added = Column(DateTime, default=datetime.now)

    sales = relationship("Sale", back_populates="phone")


class Customer(Base):
    __tablename__ = "customers"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    mobile = Column(String(10), unique=True, index=True, nullable=False)
    address = Column(String(255), default="")

    sales = relationship("Sale", back_populates="customer")


class Sale(Base):
    __tablename__ = "sales"

    id = Column(Integer, primary_key=True, index=True)
    invoice_no = Column(String(20), unique=True, index=True)
    customer_id = Column(Integer, ForeignKey("customers.id"), nullable=False)
    phone_id = Column(Integer, ForeignKey("phones.id"), nullable=False)
    quantity = Column(Integer, default=1)
    unit_price = Column(Float, nullable=False)
    cost_price = Column(Float, default=0)      # snapshot of cost at time of sale
    discount = Column(Float, default=0)
    total = Column(Float, nullable=False)
    amount_paid = Column(Float, default=0)
    payment_mode = Column(String(30), default="Cash")
    sale_date = Column(DateTime, default=datetime.now, index=True)
    notes = Column(String(255), default="")

    phone = relationship("Phone", back_populates="sales")
    customer = relationship("Customer", back_populates="sales")

    @property
    def balance(self):
        return max(self.total - self.amount_paid, 0)

    @property
    def profit(self):
        return self.total - self.cost_price * self.quantity