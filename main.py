from collections import Counter
from datetime import datetime, timedelta
from urllib.parse import quote, unquote

from fastapi import FastAPI, Request, Depends, Form, HTTPException
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from database import Base, engine
from dependcies import get_db
from models import Phone, Customer, Sale


BRANDS = ["Redmi", "Realme", "Vivo", "iQOO", "OnePlus", "Poco",
          "Google Pixel", "Motorola", "iPhone", "Samsung", "Other"]
PAYMENT_MODES = ["Cash", "UPI", "Card", "Bank Transfer", "EMI"]
SORT_OPTIONS = {
    "newest": "Newest first",
    "price_low": "Price: low to high",
    "price_high": "Price: high to low",
    "stock": "Stock: low to high",
}


class PhoneInput(BaseModel):
    brand: str = Field(min_length=2, max_length=50)
    model_name: str = Field(min_length=2, max_length=100)
    color: str = Field(default="", max_length=40)
    ram_gb: int = Field(gt=0, le=64)
    rom_gb: int = Field(gt=0, le=2048)
    cost_price: float = Field(ge=0)
    selling_price: float = Field(gt=0)
    stock: int = Field(ge=0, le=10000)


class SaleInput(BaseModel):
    customer_name: str = Field(min_length=2, max_length=100)
    mobile: str = Field(min_length=10, max_length=15)
    address: str = Field(default="", max_length=255)
    quantity: int = Field(gt=0, le=20)
    discount: float = Field(ge=0)
    amount_paid: float = Field(ge=0)
    payment_mode: str = Field(min_length=2, max_length=30)
    notes: str = Field(default="", max_length=255)


class RestockInput(BaseModel):
    quantity: int = Field(gt=0, le=10000)


class PaymentInput(BaseModel):
    amount: float = Field(gt=0)
    payment_mode: str = Field(min_length=2, max_length=30)


Base.metadata.create_all(bind=engine)

app = FastAPI()
app.mount("/static", StaticFiles(directory="static"), name="static")

templates = Jinja2Templates(directory="templates")
templates.env.filters["money"] = lambda v: "₹{:,.2f}".format(float(v or 0))
templates.env.filters["dt"] = lambda d: d.strftime("%d %b %Y, %I:%M %p") if d else "-"


# ---------- helpers (cookies, flash messages, validation) ----------

def render(request: Request, name: str, **context):
    ctx = {
        "brands": BRANDS,
        "payment_modes": PAYMENT_MODES,
        "flash": unquote(request.cookies.get("flash", "")),
    }
    ctx.update(context)
    response = templates.TemplateResponse(request=request, name=name, context=ctx)
    if "flash" in request.cookies:
        response.delete_cookie("flash")
    return response


def go(url: str, message: str = ""):
    response = RedirectResponse(url=url, status_code=303)
    if message:
        response.set_cookie("flash", quote(message), max_age=10)
    return response


def validate(model, data: dict):
    try:
        return model(**data), None
    except ValidationError as e:
        err = e.errors()[0]
        field = str(err["loc"][0]).replace("_", " ").title() if err["loc"] else "Input"
        return None, f"{field}: {err['msg']}"


def get_or_404(db: Session, model, obj_id: int):
    obj = db.query(model).filter(model.id == obj_id).first()
    if obj is None:
        raise HTTPException(status_code=404, detail=f"{model.__name__} not found")
    return obj


def parse_day(value: str):
    try:
        return datetime.strptime(value, "%Y-%m-%d")
    except (ValueError, TypeError):
        return None


def apply_sale_filters(query, start: str, end: str):
    s, e = parse_day(start), parse_day(end)
    if s:
        query = query.filter(Sale.sale_date >= s)
    if e:
        query = query.filter(Sale.sale_date < e + timedelta(days=1))
    return query


# ---------- dashboard ----------

@app.get("/")
def dashboard(request: Request, db: Session = Depends(get_db)):
    phones = db.query(Phone).all()
    sales = db.query(Sale).all()
    today = datetime.now().date()

    units_by_phone = Counter()
    revenue_by_mode = Counter()
    for s in sales:
        units_by_phone[s.phone_id] += s.quantity
        revenue_by_mode[s.payment_mode] += s.total

    phone_map = {p.id: p for p in phones}
    top_raw = [(phone_map[pid], units) for pid, units in units_by_phone.most_common(5) if pid in phone_map]
    max_units = top_raw[0][1] if top_raw else 1
    top_sellers = [(p, u, u / max_units * 100) for p, u in top_raw]

    max_mode = max(revenue_by_mode.values(), default=0) or 1
    mode_rows = [(m, amt, amt / max_mode * 100) for m, amt in revenue_by_mode.most_common()]

    today_sales = [s for s in sales if s.sale_date.date() == today]
    stats = {
        "models": len(phones),
        "stock_units": sum(p.stock for p in phones),
        "stock_cost": sum(p.stock * p.cost_price for p in phones),
        "stock_value": sum(p.stock * p.selling_price for p in phones),
        "bills": len(sales),
        "revenue": sum(s.total for s in sales),
        "profit": sum(s.profit for s in sales),
        "collected": sum(s.amount_paid for s in sales),
        "due": sum(s.balance for s in sales),
        "today_bills": len(today_sales),
        "today_revenue": sum(s.total for s in today_sales),
        "customers": db.query(func.count(Customer.id)).scalar(),
    }

    return render(
        request, "dashboard.html",
        stats=stats,
        top_sellers=top_sellers,
        mode_rows=mode_rows,
        low_stock=[p for p in phones if p.stock <= 2],
        recent=sorted(sales, key=lambda s: s.sale_date, reverse=True)[:5],
    )


# ---------- mobiles (list, brand filters, RAM/ROM filters) ----------

@app.get("/phones")
def phones_list(request: Request, brand: str | None = None, ram: str = "", rom: str = "",
                q: str = "", sort: str = "newest", db: Session = Depends(get_db)):
    if brand is None:
        brand = request.cookies.get("last_brand", "All")

    ram_val = int(ram) if ram.isdigit() else None
    rom_val = int(rom) if rom.isdigit() else None

    query = db.query(Phone)
    if brand != "All":
        query = query.filter(Phone.brand == brand)
    if ram_val:
        query = query.filter(Phone.ram_gb == ram_val)
    if rom_val:
        query = query.filter(Phone.rom_gb == rom_val)
    if q.strip():
        query = query.filter(Phone.model_name.ilike(f"%{q.strip()}%"))

    order = {
        "price_low": Phone.selling_price.asc(),
        "price_high": Phone.selling_price.desc(),
        "stock": Phone.stock.asc(),
    }.get(sort, Phone.date_added.desc())
    phones = query.order_by(order).all()

    brand_counts = dict(db.query(Phone.brand, func.count(Phone.id)).group_by(Phone.brand).all())
    ram_options = [r for (r,) in db.query(Phone.ram_gb).distinct().order_by(Phone.ram_gb).all()]
    rom_options = [r for (r,) in db.query(Phone.rom_gb).distinct().order_by(Phone.rom_gb).all()]

    response = render(
        request, "phones.html",
        phones=phones, brand=brand, ram=ram_val, rom=rom_val, q=q, sort=sort,
        sort_options=SORT_OPTIONS, ram_options=ram_options, rom_options=rom_options,
        brand_counts=brand_counts, total_all=sum(brand_counts.values()),
    )
    response.set_cookie("last_brand", brand, max_age=60 * 60 * 24 * 30)
    return response


@app.get("/phones/new")
def phone_new(request: Request):
    return render(request, "phone_form.html", phone=None, action="/phones/new")


@app.post("/phones/new")
def phone_create(
    brand: str = Form(...), model_name: str = Form(...), color: str = Form(""),
    ram_gb: str = Form(...), rom_gb: str = Form(...), cost_price: str = Form("0"),
    selling_price: str = Form(...), stock: str = Form("0"),
    db: Session = Depends(get_db),
):
    data, err = validate(PhoneInput, dict(
        brand=brand, model_name=model_name, color=color, ram_gb=ram_gb, rom_gb=rom_gb,
        cost_price=cost_price, selling_price=selling_price, stock=stock))
    if err:
        return go("/phones/new", f"Error: {err}")

    phone = Phone(**data.model_dump())
    db.add(phone)
    db.commit()
    return go(f"/phones/{phone.id}", "Phone added successfully")


@app.get("/phones/{phone_id}")
def phone_detail(phone_id: int, request: Request, db: Session = Depends(get_db)):
    phone = get_or_404(db, Phone, phone_id)
    sales = (db.query(Sale).filter(Sale.phone_id == phone.id)
             .order_by(Sale.sale_date.desc()).all())
    stats = {
        "units": sum(s.quantity for s in sales),
        "revenue": sum(s.total for s in sales),
        "profit": sum(s.profit for s in sales),
        "due": sum(s.balance for s in sales),
        "margin": ((phone.selling_price - phone.cost_price) / phone.selling_price * 100)
                  if phone.selling_price else 0,
    }
    return render(request, "phone_detail.html", phone=phone, sales=sales, stats=stats)


@app.get("/phones/{phone_id}/edit")
def phone_edit_form(phone_id: int, request: Request, db: Session = Depends(get_db)):
    phone = get_or_404(db, Phone, phone_id)
    return render(request, "phone_form.html", phone=phone, action=f"/phones/{phone_id}/edit")


@app.post("/phones/{phone_id}/edit")
def phone_update(
    phone_id: int,
    brand: str = Form(...), model_name: str = Form(...), color: str = Form(""),
    ram_gb: str = Form(...), rom_gb: str = Form(...), cost_price: str = Form("0"),
    selling_price: str = Form(...), stock: str = Form("0"),
    db: Session = Depends(get_db),
):
    phone = get_or_404(db, Phone, phone_id)
    data, err = validate(PhoneInput, dict(
        brand=brand, model_name=model_name, color=color, ram_gb=ram_gb, rom_gb=rom_gb,
        cost_price=cost_price, selling_price=selling_price, stock=stock))
    if err:
        return go(f"/phones/{phone_id}/edit", f"Error: {err}")

    for key, value in data.model_dump().items():
        setattr(phone, key, value)
    db.commit()
    return go(f"/phones/{phone_id}", "Phone updated")


@app.post("/phones/{phone_id}/restock")
def phone_restock(phone_id: int, quantity: str = Form(...), db: Session = Depends(get_db)):
    phone = get_or_404(db, Phone, phone_id)
    data, err = validate(RestockInput, {"quantity": quantity})
    if err:
        return go(f"/phones/{phone_id}", f"Error: {err}")

    phone.stock += data.quantity
    db.commit()
    return go(f"/phones/{phone_id}", f"Added {data.quantity} unit(s) to stock")


@app.post("/phones/{phone_id}/delete")
def phone_delete(phone_id: int, db: Session = Depends(get_db)):
    phone = get_or_404(db, Phone, phone_id)
    if phone.sales:
        return go(f"/phones/{phone_id}", "Error: this phone has bills and cannot be deleted")

    db.delete(phone)
    db.commit()
    return go("/phones", "Phone deleted")


# ---------- selling / billing ----------

@app.get("/sell/{phone_id}")
def sell_form(phone_id: int, request: Request, db: Session = Depends(get_db)):
    phone = get_or_404(db, Phone, phone_id)
    if phone.stock <= 0:
        return go(f"/phones/{phone_id}", "Error: this phone is out of stock")
    return render(request, "sell.html", phone=phone)


@app.post("/sell/{phone_id}")
def sell_create(
    phone_id: int,
    customer_name: str = Form(...), mobile: str = Form(...), address: str = Form(""),
    quantity: str = Form("1"), discount: str = Form("0"), amount_paid: str = Form("0"),
    payment_mode: str = Form("Cash"), notes: str = Form(""),
    db: Session = Depends(get_db),
):
    phone = get_or_404(db, Phone, phone_id)
    data, err = validate(SaleInput, dict(
        customer_name=customer_name, mobile=mobile, address=address, quantity=quantity,
        discount=discount, amount_paid=amount_paid, payment_mode=payment_mode, notes=notes))
    if err:
        return go(f"/sell/{phone_id}", f"Error: {err}")
    if data.quantity > phone.stock:
        return go(f"/sell/{phone_id}", f"Error: only {phone.stock} unit(s) in stock")

    total = max(phone.selling_price * data.quantity - data.discount, 0)
    paid = min(data.amount_paid, total)
    mobile_no = data.mobile.strip()

    customer = db.query(Customer).filter(Customer.mobile == mobile_no).first()
    if customer is None:
        customer = Customer(name=data.customer_name, mobile=mobile_no, address=data.address)
        db.add(customer)
        db.flush()
    else:
        customer.name = data.customer_name
        customer.address = data.address or customer.address

    sale = Sale(
        customer_id=customer.id,
        phone_id=phone.id,
        quantity=data.quantity,
        unit_price=phone.selling_price,
        cost_price=phone.cost_price,
        discount=data.discount,
        total=total,
        amount_paid=paid,
        payment_mode=data.payment_mode,
        sale_date=datetime.now(),
        notes=data.notes,
    )
    db.add(sale)
    db.flush()
    sale.invoice_no = f"INV-{sale.id:05d}"
    phone.stock -= data.quantity
    db.commit()

    return go(f"/invoice/{sale.id}", "Bill created successfully")


@app.get("/invoice/{sale_id}")
def invoice(sale_id: int, request: Request, db: Session = Depends(get_db)):
    sale = get_or_404(db, Sale, sale_id)
    return render(request, "invoice.html", sale=sale)


@app.post("/sales/{sale_id}/pay")
def collect_due(sale_id: int, amount: str = Form(...), payment_mode: str = Form("Cash"),
                db: Session = Depends(get_db)):
    sale = get_or_404(db, Sale, sale_id)
    data, err = validate(PaymentInput, {"amount": amount, "payment_mode": payment_mode})
    if err:
        return go(f"/invoice/{sale_id}", f"Error: {err}")
    if data.amount > sale.balance:
        return go(f"/invoice/{sale_id}", f"Error: maximum due is {sale.balance:.2f}")

    sale.amount_paid += data.amount
    db.commit()
    return go(f"/invoice/{sale_id}", "Payment received")


@app.post("/sales/{sale_id}/delete")
def sale_delete(sale_id: int, db: Session = Depends(get_db)):
    sale = get_or_404(db, Sale, sale_id)
    sale.phone.stock += sale.quantity    # give the stock back
    db.delete(sale)
    db.commit()
    return go("/sales", "Bill deleted and stock restored")


@app.get("/sales")
def sales_list(request: Request, start: str = "", end: str = "", mode: str = "",
               db: Session = Depends(get_db)):
    query = apply_sale_filters(db.query(Sale), start, end)
    if mode:
        query = query.filter(Sale.payment_mode == mode)
    sales = query.order_by(Sale.sale_date.desc()).all()

    totals = {
        "count": len(sales),
        "total": sum(s.total for s in sales),
        "paid": sum(s.amount_paid for s in sales),
        "due": sum(s.balance for s in sales),
        "profit": sum(s.profit for s in sales),
    }
    return render(request, "sales.html", sales=sales, start=start, end=end, mode=mode, totals=totals)


# ---------- customers ----------

@app.get("/customers")
def customers_list(request: Request, q: str = "", db: Session = Depends(get_db)):
    query = db.query(Customer)
    if q.strip():
        like = f"%{q.strip()}%"
        query = query.filter(or_(Customer.name.ilike(like), Customer.mobile.ilike(like)))
    customers = query.order_by(Customer.name).all()
    return render(request, "customers.html", customers=customers, q=q)


# ---------- brand sales dashboard ----------

@app.get("/brands")
def brand_dashboard(request: Request, start: str = "", end: str = "", db: Session = Depends(get_db)):
    rows = {}

    def row(brand: str):
        return rows.setdefault(brand, {
            "brand": brand, "models": 0, "stock": 0, "stock_value": 0.0,
            "units": 0, "revenue": 0.0, "profit": 0.0,
        })

    for p in db.query(Phone).all():
        r = row(p.brand)
        r["models"] += 1
        r["stock"] += p.stock
        r["stock_value"] += p.stock * p.selling_price

    for s in apply_sale_filters(db.query(Sale), start, end).all():
        r = row(s.phone.brand)
        r["units"] += s.quantity
        r["revenue"] += s.total
        r["profit"] += s.profit

    data = sorted(rows.values(), key=lambda r: r["revenue"], reverse=True)
    total_rev = sum(r["revenue"] for r in data) or 1
    max_rev = max((r["revenue"] for r in data), default=0) or 1
    for r in data:
        r["share"] = r["revenue"] / total_rev * 100
        r["bar"] = r["revenue"] / max_rev * 100

    return render(request, "brands.html", rows=data, start=start, end=end)