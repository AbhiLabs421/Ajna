"""The invoice design: one fixed layout, and arithmetic nobody has to trust.

The caller gives parties, items, rates and tax percentages. Every amount on
the page is worked out here in exact decimals. If the caller also states a
total and it disagrees, nothing is written: a wrong invoice that looks right
is worse than none. Nothing is made up either: a missing invoice number or
date stays missing, and is mentioned.
"""

import json
import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from . import OfficeError
from . import pdfwrite as pw

# code -> (symbol, decimals, whole unit, small unit)
CURRENCIES = {
    "INR": ("\u20b9", 2, "rupees", "paise"), "USD": ("$", 2, "dollars", "cents"),
    "EUR": ("\u20ac", 2, "euros", "cents"), "GBP": ("\u00a3", 2, "pounds", "pence"),
    "AUD": ("A$", 2, "dollars", "cents"), "CAD": ("C$", 2, "dollars", "cents"),
    "SGD": ("S$", 2, "dollars", "cents"), "AED": ("AED ", 2, "dirhams", "fils"),
    "JPY": ("\u00a5", 0, "yen", ""),
}

SAMPLE = {
    "title": "Tax invoice", "number": "INV-001", "date": "28 December 2026", "due": "12 January 2027",
    "currency": "INR",
    "from": {"name": "Your Company", "address": ["Street and number", "City, PIN"],
             "tax_id": "GSTIN 00AAAAA0000A0Z0", "email": "billing@example.com"},
    "to": {"name": "Customer Name", "address": ["Street and number", "City, PIN"]},
    "items": [
        {"description": "Website design", "hsn": "998314", "qty": 1, "rate": 40000, "tax": 18},
        {"description": "Hosting, one year", "qty": 12, "unit": "months", "rate": 500, "tax": 18},
    ],
    "discount": "5%", "tax_name": "GST", "tax_split": ["CGST", "SGST"], "paid": 0,
    "payment": {"Account name": "Your Company", "Account number": "0000000000", "IFSC": "XXXX0000000"},
    "notes": "Thank you for your business.",
}

_SAME = {
    "invoice_number": "number", "invoice_no": "number", "no": "number", "invoice_date": "date",
    "due_date": "due", "seller": "from", "vendor": "from", "company": "from", "buyer": "to",
    "customer": "to", "client": "to", "bill_to": "to", "line_items": "items", "lines": "items",
    "grand_total": "total", "amount_paid": "paid", "bank": "payment", "bank_details": "payment", "note": "notes",
}
_SAME_ITEM = {
    "item": "description", "name": "description", "product": "description", "service": "description",
    "desc": "description", "quantity": "qty", "price": "rate", "unit_price": "rate", "tax_rate": "tax",
    "tax_percent": "tax", "gst": "tax", "vat": "tax", "sac": "hsn", "hsn_code": "hsn", "total": "amount",
}
_FIELDS = {"title", "number", "date", "due", "currency", "from", "to", "items", "discount", "tax_name",
           "tax_split", "paid", "payment", "notes", "terms", "total"}
_PARTY = ("name", "address", "tax_id", "email", "phone", "website")


def _money(value, what):
    if isinstance(value, bool) or value is None:
        raise OfficeError("%s must be a number" % what)
    text = str(value)
    if isinstance(value, str):
        # "Rs. 500" is 500, not .500; "1,50,000" is grouped, "1,5" is not a
        # number anybody can be sure of.
        m = re.match(r"^\s*(-?)\s*[^\d.,-]*\.?\s*(-?)((?:\d{1,3}(?:,\d{2,3})*,\d{3}|\d+)(?:\.\d+)?)\s*[^\d.,]*\s*$", value)
        if not m:
            raise OfficeError("%s is not a number that can be read safely: %r" % (what, value))
        text = ("-" if m.group(1) or m.group(2) else "") + m.group(3).replace(",", "")
    try:
        number = Decimal(text)
    except InvalidOperation:
        raise OfficeError("%s is not a number: %r" % (what, value))
    if not number.is_finite():
        raise OfficeError("%s is not a number: %r" % (what, value))
    return number


def _rename(given, names):
    out = {}
    for key, value in given.items():
        key = re.sub(r"[\s-]+", "_", str(key).strip().lower())
        key = names.get(key, key)
        if key in out:
            raise OfficeError("%r is given twice" % key)
        out[key] = value
    return out


def grouped(value, places, indian):
    """1234567.5 as 12,34,567.50 (Indian) or 1,234,567.50."""
    text = "{:,.{p}f}".format(abs(value), p=places)
    if indian:
        whole, dot, cents = "{:.{p}f}".format(abs(value), p=places).partition(".")
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while head:
            parts.insert(0, head[-2:])
            head = head[:-2]
        text = ",".join(parts + [tail]) + dot + cents
    return ("-" if value < 0 else "") + text


_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
         "sixteen seventeen eighteen nineteen").split()
_TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()


def in_words(n, indian=False):
    """A whole number in English words, in lakh and crore when `indian`."""
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + ("-" + _ONES[n % 10] if n % 10 else "")
    scale = ((10 ** 7, "crore"), (10 ** 5, "lakh"), (1000, "thousand"), (100, "hundred")) if indian else (
        (10 ** 12, "trillion"), (10 ** 9, "billion"), (10 ** 6, "million"), (1000, "thousand"), (100, "hundred"))
    for size, name in scale:
        if n >= size:
            rest = n % size
            return in_words(n // size, indian) + " " + name + (" " + in_words(rest, indian) if rest else "")


def work_out(data):
    """Check the data and do the arithmetic. Returns a dict ready to draw."""
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError as exc:
            raise OfficeError("the invoice data is not valid JSON: %s" % exc)
    if not isinstance(data, dict):
        raise OfficeError("invoice data must be an object with from, to and items")
    data = _rename(data, _SAME)
    notes = ["not used: %s" % k for k in data if k not in _FIELDS]
    code = str(data.get("currency") or "INR").strip().upper()
    code = {"\u20b9": "INR", "RS": "INR", "RS.": "INR", "$": "USD", "\u20ac": "EUR", "\u00a3": "GBP"}.get(code, code)
    if not re.match(r"^[A-Z]{3}$", code):
        raise OfficeError("currency must be a three-letter code like INR or USD, not %r" % code)
    symbol, places, unit, cents = CURRENCIES.get(code, (code + " ", 2, "", ""))
    step = Decimal(1).scaleb(-places)
    rounded = lambda v: v.quantize(step, rounding=ROUND_HALF_UP)

    parties = {}
    for side in ("from", "to"):
        party = data.get(side)
        party = {"name": party} if isinstance(party, str) else party
        if not isinstance(party, dict) or not str(party.get("name") or "").strip():
            raise OfficeError("the invoice needs %r with at least a name" % side)
        party = _rename(party, {"gstin": "tax_id", "vat_id": "tax_id", "gst": "tax_id", "mobile": "phone"})
        notes += ["not used: %s.%s" % (side, k) for k in party if k not in _PARTY]
        address = party.get("address") or []
        lines = address.split("\n") if isinstance(address, str) else [str(a) for a in address]
        parties[side] = [str(party["name"])] + lines + [str(party[k]) for k in _PARTY[2:] if party.get(k)]

    raw = data.get("items")
    if not isinstance(raw, list) or not raw:
        raise OfficeError("the invoice needs at least one item")
    items = []
    for n, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            raise OfficeError("item %d must be an object with description, qty and rate" % n)
        item = _rename(item, _SAME_ITEM)
        name = str(item.get("description") or "").strip()
        if not name:
            raise OfficeError("item %d has no description" % n)
        if item.get("rate") is None:
            raise OfficeError("item %d (%s) has no rate" % (n, name))
        qty = _money(1 if item.get("qty") is None else item["qty"], "the quantity of item %d" % n)
        rate = _money(item["rate"], "the rate of item %d" % n)
        tax = _money(item.get("tax") or 0, "the tax of item %d" % n)
        if tax < 0 or tax > 100:
            raise OfficeError("the tax of item %d is a percentage, not %s" % (n, tax))
        amount = rounded(qty * rate)
        if item.get("amount") is not None and rounded(_money(item["amount"], "the amount of item %d" % n)) != amount:
            raise OfficeError("item %d (%s): %s x %s is %s, but the data says %s. Nothing was written"
                              % (n, name, qty, rate, amount, item["amount"]))
        notes += ["not used: items[%d].%s" % (n, k) for k in item
                  if k not in ("description", "qty", "rate", "tax", "unit", "hsn", "amount")]
        items.append({"description": name, "hsn": str(item.get("hsn") or ""), "qty": qty,
                      "unit": str(item.get("unit") or ""), "rate": rate, "tax": tax, "amount": amount})

    subtotal = sum(i["amount"] for i in items)
    given = data.get("discount") or 0
    percent = isinstance(given, str) and given.strip().endswith("%")
    discount = _money(given, "the discount")
    label = "Discount"
    if percent:
        label = "Discount (%s%%)" % pw._num(discount)
        discount = rounded(subtotal * discount / 100)
    discount = rounded(discount)
    if discount < 0 or discount > max(subtotal, 0):
        raise OfficeError("the discount (%s) is more than the items add up to (%s)" % (discount, subtotal))

    # The discount is shared over the items in proportion, so each tax rate is
    # charged on what is really paid. The last item takes the odd cent.
    left, bases = discount, {}
    for n, item in enumerate(items):
        share = left if n == len(items) - 1 else rounded(discount * item["amount"] / subtotal) if subtotal else Decimal(0)
        left -= share
        bases[item["tax"]] = bases.get(item["tax"], 0) + item["amount"] - share
    rows = [("Subtotal", subtotal)]
    if discount:
        rows += [(label, -discount), ("Taxable amount", subtotal - discount)]
    split = data.get("tax_split") or []
    if isinstance(split, str):
        split = [s.strip() for s in re.split(r"[,+/]", split) if s.strip()]
    total, name = subtotal - discount, str(data.get("tax_name") or "Tax")
    for rate in sorted(r for r in bases if r):
        for part in split or [name]:
            each = rate / len(split or [name])
            tax = rounded(bases[rate] * each / 100)
            total += tax
            on = " on %s" % grouped(bases[rate], places, code == "INR") if len([r for r in bases if r]) > 1 else ""
            rows.append(("%s %s%%%s" % (part, pw._num(each), on), tax))
    if data.get("total") is not None:
        said = rounded(_money(data["total"], "the total"))
        if said != total:
            raise OfficeError("the items, discount and tax add up to %s, but the data says the total is %s. "
                              "Nothing was written; correct one of them" % (total, said))
    paid = rounded(_money(data.get("paid") or 0, "the amount paid"))
    words = ""
    if unit and total >= 0 and total < 10 ** 14:
        whole = int(total)
        small = int((total - whole) * 10 ** places)
        words = in_words(whole, code == "INR") + " " + (unit[:-1] if whole == 1 and unit.endswith("s") else unit)
        if small:
            words += " and %s %s" % (in_words(small), cents)
        words = words[0].upper() + words[1:] + " only"
    for key in ("number", "date"):
        if not data.get(key):
            notes.append("no invoice %s was given, so none is printed" % key)
    payment = data.get("payment") or {}
    if not isinstance(payment, dict):
        payment = {"Payment": payment}
    text = lambda key: str(data.get(key) or "").strip()
    return {"title": text("title") or "Invoice", "number": text("number"), "date": text("date"), "due": text("due"),
            "from": parties["from"], "to": parties["to"], "items": items, "rows": rows, "total": total,
            "paid": paid, "words": words, "payment": {str(k): str(v) for k, v in payment.items()},
            "notes": text("notes"), "terms": text("terms"), "symbol": symbol, "places": places,
            "indian": code == "INR", "warnings": notes, "code": code}


def write(path, data):
    """Draw the invoice. Returns {"pages", "bytes", "missing", "total", "warnings"}."""
    inv = work_out(data)
    page = pw.Canvas("%s %s" % (inv["title"], inv["number"]) if inv["number"] else inv["title"], inv["from"][0])
    symbol = inv["symbol"]
    if any(page.fonts.find(c, b) is None for c in symbol for b in (False, True)):
        symbol = "Rs. " if inv["code"] == "INR" else inv["code"] + " "
    cash = lambda v, mark=symbol: ("-" if v < 0 else "") + mark + grouped(abs(v), inv["places"], inv["indian"])
    x, width = pw.MARGIN, pw.PAGE[0] - 2 * pw.MARGIN
    edge = x + width

    def lines(text, at, room, size=9.5, style="", color=pw.INK, lead=1.4):
        for part in text.split("\n"):
            for line in page.wrap([(pw.clean(part), style, None)], size, room):
                if page.y + size * lead > page.bottom:
                    page.new_page()
                page.spans(at, page.y + size, line, size, color)
                page.y += size * lead

    page.box(0, 0, pw.PAGE[0], 7, pw.ACCENT)
    top = page.y
    lines(inv["title"], x, width * 0.55, 24, "b", lead=1.15)
    left_end = page.y
    page.y = top + 3
    for label, value in (("Number", inv["number"]), ("Date", inv["date"]), ("Due", inv["due"])):
        if value:
            value = pw.clean(value)
            page.right(edge, page.y + 9.5, value, "b", 9.5)
            page.right(edge - page.fonts.width(value, "b", 9.5) - 8, page.y + 9.5, label, "", 9.5, pw.MUTE)
            page.y += 15
    page.y = max(page.y, left_end) + 22

    start, ends = page.y, []
    for at, label, party in ((x, "From", inv["from"]), (x + width / 2 + 10, "Bill to", inv["to"])):
        page.y = start
        lines(label, at, width / 2 - 20, 8.5, "", pw.MUTE)
        page.y += 2
        lines(party[0], at, width / 2 - 20, 11, "b")
        for line in party[1:]:
            lines(line, at, width / 2 - 20, 9.5)
        ends.append(page.y)
    page.y = max(ends) + 22

    items = inv["items"]
    with_hsn, with_tax = any(i["hsn"] for i in items), any(i["tax"] for i in items)
    header = ["Description"] + ["HSN/SAC"] * with_hsn + ["Qty", "Rate"] + ["Tax"] * with_tax + ["Amount"]
    amount = lambda v: grouped(v, max(inv["places"], -v.as_tuple().exponent if -v.as_tuple().exponent < 5 else 0),
                               inv["indian"])
    esc = lambda t: re.sub(r"([\\`*_\[\]<])", r"\\\1", t) if "<" not in t else t.replace("*", r"\*").replace("_", r"\_")
    rows = [header]
    for i in items:
        qty = format(i["qty"].normalize(), "f") + (" " + i["unit"] if i["unit"] else "")
        rows.append([esc(i["description"])] + [esc(i["hsn"])] * with_hsn + [qty, amount(i["rate"])]
                    + [pw._num(i["tax"]) + "%"] * with_tax + [grouped(i["amount"], inv["places"], inv["indian"])])
    pw.table(page, rows, x, width, 9.5, 6, align=[False] + [False] * with_hsn + [True] * (3 + with_tax), first=True)
    page.y += 12

    block = 16 * len(inv["rows"]) + 34 + (32 if inv["paid"] else 0)
    if page.y + block > page.bottom:                # the sums stay together
        page.new_page()
    from_x = x + width * 0.5
    for label, value in inv["rows"]:
        page.text(from_x, page.y + 10, pw.clean(label), "", 9.5, pw.MUTE)
        page.right(edge - 6, page.y + 10, cash(value), "", 9.5)
        page.y += 16
    page.y += 4
    page.box(from_x - 8, page.y, edge - from_x + 8, 26, pw.ACCENT)
    page.text(from_x, page.y + 17, "Total", "b", 11, "FFFFFF")
    page.right(edge - 6, page.y + 17, cash(inv["total"]), "b", 12, "FFFFFF")
    page.y += 30
    if inv["paid"]:
        for label, value, style in (("Paid", -inv["paid"], ""), ("Balance due", inv["total"] - inv["paid"], "b")):
            page.text(from_x, page.y + 10, label, style, 9.5)
            page.right(edge - 6, page.y + 10, cash(value), style, 9.5)
            page.y += 16
    page.y += 12
    if inv["words"]:
        lines("Amount in words", x, width, 8.5, "", pw.MUTE)
        lines(inv["words"], x, width, 10)
        page.y += 12
    if inv["payment"]:
        if page.y + 14 * len(inv["payment"]) + 14 > page.bottom:
            page.new_page()
        lines("Payment", x, width, 8.5, "", pw.MUTE)
        for label, value in inv["payment"].items():
            label = pw.clean(label)
            page.text(x, page.y + 9.5, label, "", 9.5, pw.MUTE)
            lines(value, x + max(110, page.fonts.width(label, "", 9.5) + 10), width - 130, 9.5)
        page.y += 12
    for label, value in (("Notes", inv["notes"]), ("Terms", inv["terms"])):
        if value:
            lines(label, x, width, 8.5, "", pw.MUTE)
            lines(value, x, width, 9.5)
            page.y += 10
    pw.footer(page, page.title)
    size = page.save(path)
    return {"pages": len(page.pages), "bytes": size, "missing": dict(page.fonts.missing),
            "total": cash(inv["total"]), "warnings": inv["warnings"]}
