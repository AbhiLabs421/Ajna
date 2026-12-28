"""How often does `ajna ask` find the right passage, and can a wrong quote pass?

    python bench/library_eval.py

Two measurements, neither of which needs a model:

  1. 40 questions over seven small made-up documents. Questions and answers
     were written before the search was first run on them. Counted: is the
     answer in the first passage, the first three, and the eight that the
     model is given.
  2. Every sentence of those documents is damaged in ways a careless model
     would damage it (a digit changed, a "not" dropped, a word swapped, words
     removed from the middle) and offered as a quote. None may be accepted.
"""

import os
import random
import re
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from ajna import library                                    # noqa: E402
from ajna.office import docx, sheets                        # noqa: E402

LEASE = """# Lease agreement
## 1. Parties and premises
This lease is made between Harbour Estates (the landlord) and Pinewood Studio (the tenant) for the second floor of 14 Quay Street.
## 2. Rent
The monthly rent is 48,500 rupees, payable in advance on or before the fifth day of each month. A late payment carries interest at 1.5% per month on the amount outstanding.
## 3. Security deposit
The tenant has paid a deposit equal to three months of rent. The deposit is not refundable if the tenant leaves within the first year. Otherwise it is returned within 21 days of handing back the keys, less the cost of repairs.
## 4. Term and ending the lease
The lease runs for 36 months from 1 April 2025. Either party may terminate it by giving sixty days written notice after the first year.
## 5. Repairs
The landlord repairs the roof, the outer walls and the lift. The tenant repairs everything inside the premises, including plumbing and light fittings.
## 6. Use
The premises may be used as a design office only. Cooking with an open flame, overnight stays and storing solvents are not allowed. Dogs are allowed if the landlord agrees in writing."""

HANDBOOK = """# Employee handbook
## Working hours
The office is open from 9:30 to 18:30. Staff choose their own eight hours, but everyone is present between 11:00 and 16:00.
## Annual leave
Every employee earns 22 days of paid leave a year. Up to eight unused days move to the next year; the rest lapse on 31 March.
## Sick leave
Sick leave is ten days a year. A doctor's certificate is needed from the third day in a row.
## Parental leave
A birth parent receives 26 weeks at full pay. The other parent receives four weeks, to be taken within six months of the birth.
## Expenses
Claims are filed within 30 days with a receipt. Meals while travelling are repaid up to 1,200 rupees a day. Alcohol is never repaid.
## Remote work
Staff may work from home two days a week. Working from another country needs approval from the people team four weeks ahead.
## Leaving
The notice period is 30 days during probation and 90 days after it. Unused leave is paid out with the final salary."""

WARRANTY = """Kestrel 300 pump: warranty

The pump is covered for 24 months from the date of purchase. The motor winding is covered for five years.

The warranty does not cover damage from running the pump dry, from water hotter than 60 degrees, or from repairs by anyone who is not a Kestrel service partner.

To claim, send the serial number and the invoice to the service desk. A replacement ships within seven working days of approval. The buyer pays the return freight; Kestrel pays the freight of the replacement.

Registering the pump online within 45 days of purchase adds twelve months to the cover."""

MINUTES = """Minutes of the residents' meeting, 14 June

Present: 31 of 48 flats, so the quorum of 25 was met.

1. Painting. Three quotes were opened. The meeting chose Bright Coat at 6,80,000 rupees; work starts after the monsoon, on 6 October.
2. Water. The tank is cleaned every four months from now on, instead of every six.
3. Parking. Visitors may park for up to four hours. A second car per flat costs 750 rupees a month.
4. Lift. The maintenance contract with Orbit Lifts was renewed for two years.
5. Treasurer. Meera Joshi was elected treasurer and takes over from Dev Rao on 1 July."""

RECIPE = """<html><head><title>Kitchen notes</title><style>p{color:red}</style></head><body>
<h1>Sourdough, the short version</h1><p>Feed the starter twelve hours before mixing. Use 500 g of flour, 350 g of water, 100 g of starter and 10 g of salt.</p>
<p>Prove the shaped loaf in the fridge overnight, then bake it at 240 degrees for 40 minutes, the first 20 with the lid on.</p>
<script>var hidden = "the secret oven setting is 999";</script></body></html>"""

PRICES = [["SKU", "Product", "City", "Price", "Stock"],
          ["K-100", "Kestrel 100", "Pune", 8400, 12], ["K-200", "Kestrel 200", "Pune", 11900, 0],
          ["K-300", "Kestrel 300", "Nagpur", 17250, 31], ["K-300X", "Kestrel 300 marine", "Kochi", 24800, 4],
          ["H-20", "Hose 20 m", "Pune", 1350, 240], ["F-05", "Inlet filter", "Nagpur", 420, 88]]

SECURITY = """# Backup and access policy
Backups run every night at 02:00 and are kept for 35 days. A restore is tested on the first Monday of each quarter.

Passwords have at least 14 characters. Accounts lock for 15 minutes after five failed attempts.

A lost laptop is reported to the security desk within two hours. Personal devices may read mail but may not store customer records.

Access of people who leave is removed on their last working day. Priya Nair owns this policy and reviews it every May."""

# (question, file, text that must be in the passage)
QUESTIONS = [
    ("What is the monthly rent?", "lease", "48,500"),
    ("What interest is charged when rent is late?", "lease", "1.5%"),
    ("Does the tenant get the deposit back after leaving early?", "lease", "not refundable"),
    ("How soon is the security deposit returned?", "lease", "21 days"),
    ("How much notice ends the lease?", "lease", "sixty days"),
    ("How long does the lease run?", "lease", "36 months"),
    ("Who fixes the lift in the building we rent?", "lease", "the lift"),
    ("Who pays for plumbing repairs?", "lease", "plumbing"),
    ("Are pets allowed in the premises?", "lease", "Dogs are allowed"),
    ("Can someone sleep in the office overnight?", "lease", "overnight stays"),
    ("How many days of annual leave do employees get?", "handbook", "22 days"),
    ("How many unused leave days carry over?", "handbook", "eight unused days"),
    ("When is a doctor's certificate needed?", "handbook", "third day"),
    ("How long is maternity leave?", "handbook", "26 weeks"),
    ("How many weeks does the other parent get?", "handbook", "four weeks"),
    ("What is the daily meal limit when travelling?", "handbook", "1,200"),
    ("Is alcohol reimbursed?", "handbook", "Alcohol is never repaid"),
    ("How many days can I work from home?", "handbook", "two days a week"),
    ("What is the notice period after probation?", "handbook", "90 days"),
    ("What are the core hours everyone must be present?", "handbook", "11:00"),
    ("How long is the pump warranty?", "warranty", "24 months"),
    ("How long is the motor winding covered?", "warranty", "five years"),
    ("Is damage from running dry covered?", "warranty", "running the pump dry"),
    ("Who pays return shipping on a claim?", "warranty", "return freight"),
    ("How do I extend the warranty?", "warranty", "adds twelve months"),
    ("What was the quorum?", "minutes", "quorum of 25"),
    ("Who won the painting work and for how much?", "minutes", "6,80,000"),
    ("How often is the water tank cleaned?", "minutes", "every four months"),
    ("What does a second car cost?", "minutes", "750"),
    ("Who is the new treasurer?", "minutes", "Meera Joshi"),
    ("How much flour goes in the bread?", "kitchen", "500 g of flour"),
    ("At what temperature is the loaf baked?", "kitchen", "240 degrees"),
    ("What does the Kestrel 200 cost?", "prices", "11900"),
    ("How many inlet filters are in stock?", "prices", "88"),
    ("Which city stocks the marine pump?", "prices", "Kochi"),
    ("How long are backups kept?", "security", "35 days"),
    ("What is the minimum password length?", "security", "14 characters"),
    ("How fast must a lost laptop be reported?", "security", "two hours"),
    ("When does a locked account open again?", "security", "15 minutes"),
    ("Who owns the backup policy?", "security", "Priya Nair"),
]


def build(folder):
    docx.write(os.path.join(folder, "lease.docx"), LEASE)
    sheets.write_xlsx(os.path.join(folder, "prices.xlsx"), [("Pumps", PRICES)])
    for name, text in (("handbook.md", HANDBOOK), ("warranty.txt", WARRANTY), ("minutes.txt", MINUTES),
                       ("kitchen.html", RECIPE), ("security.md", SECURITY)):
        with open(os.path.join(folder, name), "w", encoding="utf-8") as fh:
            fh.write(text)


def damaged(sentence, rng):
    """Wrong versions of a sentence, each differing in a way that matters."""
    out = []
    digits = [m.start() for m in re.finditer(r"\d", sentence)]
    if digits:
        i = rng.choice(digits)
        out.append(sentence[:i] + str((int(sentence[i]) + rng.randint(1, 8)) % 10) + sentence[i + 1:])
        out.append(sentence[:i] + "7" + sentence[i:])
    out.append(re.sub(r"\b(not|never) ", "", sentence, count=1))
    out.append(re.sub(r"\b(is|are|may|does) (?!not)", r"\1 not ", sentence, count=1))
    parts = sentence.split()
    if len(parts) > 6:
        i = rng.randrange(1, len(parts) - 3)
        out.append(" ".join(parts[:i] + parts[i + 2:]))
        out.append(" ".join(parts[:i] + ["seldom"] + parts[i + 1:]))
        out.append(" ".join(parts[:i]) + " ... " + " ".join(parts[i + 2:]))
    return [d for d in dict.fromkeys(out) if d != sentence]


def main():
    rng = random.Random(11)
    with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory() as store:
        build(folder)
        with library.Library(folder, store=store) as lib:
            state = lib.sync()
            print("%d files, %d passages, problems: %s" % (state.files, state.passages, state.problems or "none"))
            ranks = []
            for question, file, expect in QUESTIONS:
                hits = lib.search(question, library.SHOWN)
                rank = next((i for i, h in enumerate(hits) if h.file.startswith(file) and expect in h.text), None)
                ranks.append(rank)
                if rank is None or rank > 2:
                    print("  rank %s: %s" % ("-" if rank is None else rank + 1, question))
            for top in (1, 3, library.SHOWN):
                print("answer in the first %d: %d of %d" % (top, sum(r is not None and r < top for r in ranks), len(ranks)))

            sections = lib.all_sections()
            texts = [library._tidy(lib._section(s)[3]) for s in sections]
            whole = " \n ".join(texts)
            true = good = tried = passed = 0
            for text in texts:
                for sentence in re.split(r"(?<=[.!?]) +", text):
                    if len(library._WORD.findall(sentence)) < 4:
                        continue
                    true += 1
                    good += lib.verify(sentence, sections=sections) is not None
                    for wrong in damaged(sentence, rng):
                        if library._fold(wrong)[0] in library._fold(whole)[0]:
                            continue                # by chance still a true quote
                        tried += 1
                        if lib.verify(wrong, sections=sections):
                            passed += 1
                            print("  WRONG QUOTE ACCEPTED: %s" % wrong)
            print("true sentences accepted: %d of %d" % (good, true))
            print("damaged quotes accepted: %d of %d" % (passed, tried))
    return 1 if passed else 0


if __name__ == "__main__":
    sys.exit(main())
