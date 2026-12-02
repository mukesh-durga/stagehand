"""Reproducible evaluation dataset for model routing (no external data).

Every task carries a deterministic reference and a scorer; nothing here needs an
LLM judge. Generated items use a seeded RNG; hand-written items are synthetic
(no real people or customers).

Split (Phase 19, ``evals.splits``): within each category, tasks are ordered by a
stable hash of their id. The first 60% are what routers learn from, divided
into ``tuning`` (first 45%) and ``dev`` (next 15%, parameter selection); the
rest are ``heldout`` (reporting only). The held-out set is the same 82 tasks as
before Phase 19; ``tuning`` + ``dev`` equals the former ``explore`` set.
"""

from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass, field
from typing import Any

TOOLS_CATALOG = """Available tools:
- calculator: evaluate an arithmetic expression. arguments: {"expression": string}
- mock_search: search a knowledge base. arguments: {"query": string}
- mock_create_ticket: open a support ticket. arguments: {"title": string, "severity": "low"|"medium"|"high"|"critical"}
- mock_send_notification: notify a person by email. arguments: {"recipient": email, "message": string}"""


@dataclass
class Task:
    id: str
    category: str
    difficulty: str  # easy | medium | hard
    system: str
    user: str
    expected: Any
    scorer: str
    max_tokens: int = 128
    format: Any = None  # "json" or a JSON schema for structured output
    meta: dict[str, Any] = field(default_factory=dict)
    split: str = ""

    def messages(self) -> list[dict[str, str]]:
        return [{"role": "system", "content": self.system}, {"role": "user", "content": self.user}]


def _hash(task_id: str) -> int:
    return int(hashlib.sha256(task_id.encode()).hexdigest(), 16)


# --- hand-written synthetic items --------------------------------------------------

SENTIMENT = [
    ("The battery lasts two full days and charging is quick.", "positive", "easy"),
    ("It broke after one week and support never replied.", "negative", "easy"),
    ("Arrived on Tuesday in a brown box.", "neutral", "easy"),
    ("Absolutely love the screen, colors are stunning.", "positive", "easy"),
    ("Worst purchase I have made this year.", "negative", "easy"),
    ("The manual is 40 pages long.", "neutral", "easy"),
    ("Setup took five minutes and everything just worked.", "positive", "easy"),
    ("The app crashes every time I open settings.", "negative", "easy"),
    ("It comes in three colors.", "neutral", "easy"),
    ("Great, another update that deletes my saved playlists.", "negative", "hard"),
    ("Not bad at all, honestly better than I expected.", "positive", "hard"),
    ("I wouldn't say it's terrible.", "neutral", "hard"),
    ("Oh fantastic, the 'waterproof' watch died in the shower.", "negative", "hard"),
    ("Can't complain; it does what the box says.", "positive", "hard"),
    ("The price went up but the quality did not go down.", "positive", "hard"),
    ("Delivery was late, but the product itself is flawless.", "positive", "hard"),
    ("It's fine I guess, nothing special either way.", "neutral", "hard"),
    ("I returned it, then bought it again because nothing else compares.", "positive", "hard"),
    ("Sure, if you enjoy waiting forty minutes for it to boot.", "negative", "hard"),
    ("The color is described as 'ocean blue'.", "neutral", "easy"),
    ("Exceeded every expectation I had.", "positive", "easy"),
    ("Never again. Refund requested.", "negative", "easy"),
    ("Lighter than the previous model, which my back appreciates.", "positive", "medium"),
    ("The fan is loud enough to drown out my calls.", "negative", "medium"),
    ("Ships with a USB-C cable and no charger.", "neutral", "medium"),
    ("Not the cheapest, but you get what you pay for.", "positive", "hard"),
    ("I expected more from a brand this famous.", "negative", "medium"),
    ("Weighs 1.2 kilograms.", "neutral", "easy"),
    ("My kids fight over who gets to use it.", "positive", "medium"),
    ("Works perfectly — as a paperweight.", "negative", "hard"),
]

TICKETS = [
    ("I was charged twice for my March subscription.", "billing", "easy"),
    ("The export button returns a 500 error.", "technical", "easy"),
    ("How do I change the email on my account?", "account", "easy"),
    ("Do you have an office in Lisbon?", "other", "easy"),
    ("My invoice shows the wrong company name.", "billing", "easy"),
    ("The API times out when I upload files over 10MB.", "technical", "easy"),
    ("I forgot my password and the reset link expired.", "account", "easy"),
    ("Are you hiring designers?", "other", "easy"),
    ("Please cancel auto-renewal before the next billing cycle.", "billing", "medium"),
    ("Dashboard charts are blank since yesterday's release.", "technical", "medium"),
    ("Add my colleague as an admin on our workspace.", "account", "medium"),
    ("Can I get a refund for the unused months?", "billing", "medium"),
    ("SSO login loops back to the sign-in page.", "account", "hard"),
    ("The webhook fires twice and we get billed twice for the same order.", "technical", "hard"),
    ("Why did my plan price change without notice?", "billing", "medium"),
    ("Two-factor codes never arrive by SMS.", "account", "hard"),
    ("Rate limit errors appear even at low traffic.", "technical", "medium"),
    ("Is there a student discount?", "billing", "hard"),
    ("Your status page says all green but nothing loads.", "technical", "medium"),
    ("Please delete all my personal data.", "account", "hard"),
    ("What's the best way to reach your sales team?", "other", "medium"),
    ("Merge my two accounts into one.", "account", "medium"),
    ("The tax amount on my receipt looks wrong.", "billing", "medium"),
    ("Do you sponsor open-source projects?", "other", "medium"),
]

TOOL_SELECTION = [
    ("What is 18% of 2,450?", "calculator", "easy"),
    ("Find our documentation about API rate limits.", "mock_search", "easy"),
    ("Open a ticket: checkout page is down for all users.", "mock_create_ticket", "easy"),
    ("Email alex@example.com that the deploy finished.", "mock_send_notification", "easy"),
    ("Multiply 37 by 12 and subtract 9.", "calculator", "easy"),
    ("Look up the refund policy.", "mock_search", "easy"),
    ("Log a low-severity bug: tooltip typo on the settings page.", "mock_create_ticket", "medium"),
    ("Let ops@example.com know the backup completed.", "mock_send_notification", "medium"),
    ("How many seconds are in 3.5 hours?", "calculator", "medium"),
    ("What does our knowledge base say about SSO setup?", "mock_search", "medium"),
    ("Customers report payments failing; we need this tracked as critical.", "mock_create_ticket", "hard"),
    ("Ping dana@example.com: the contract is ready for review.", "mock_send_notification", "medium"),
    ("If 3 servers cost $412.50 each per month, what is the yearly total?", "calculator", "hard"),
    ("Is there an article explaining webhook retries?", "mock_search", "medium"),
    ("The mobile app crashes on launch for iOS 17 users — make sure engineering sees it.", "mock_create_ticket", "hard"),
    ("Tell the on-call engineer at oncall@example.com that latency is back to normal.", "mock_send_notification", "hard"),
    ("Divide 7,200 by 48.", "calculator", "easy"),
    ("Search for the onboarding checklist.", "mock_search", "easy"),
    ("Record an issue: the export CSV has the wrong date format, medium priority.", "mock_create_ticket", "medium"),
    ("Send a note to finance@example.com that invoices went out.", "mock_send_notification", "easy"),
    ("What's 2 to the power of 10, minus 24?", "calculator", "medium"),
    ("Do we have docs on data retention?", "mock_search", "hard"),
    ("Users can't reset passwords; we need someone to track and fix this.", "mock_create_ticket", "hard"),
    ("Remind sam@example.com about tomorrow's incident review.", "mock_send_notification", "medium"),
]

SUMMARIES = [
    ("The quarterly report shows revenue grew 12 percent while operating costs fell 3 percent. "
     "The company attributes the growth to its new subscription tier and lower cloud spending. "
     "Management expects similar results next quarter but warns about currency risk.",
     ["revenue", "12", "subscription", "currency"], 40, "medium"),
    ("A water main break closed Elm Street between 3rd and 5th Avenue on Monday morning. "
     "Crews expect repairs to finish by Wednesday. Residents should use Oak Street as a detour.",
     ["elm street", "wednesday", "oak street"], 30, "easy"),
    ("The library will extend weekend hours starting in June, opening at 9am instead of 11am on "
     "Saturdays and Sundays. The change follows a survey in which 70 percent of members asked for "
     "earlier access. Funding comes from a city grant.", ["june", "9am", "survey", "grant"], 35, "medium"),
    ("Researchers tested a new battery chemistry that retains 90 percent of capacity after 2,000 "
     "charge cycles, compared with 1,000 cycles for current cells. The material is cheaper but "
     "harder to manufacture at scale, which may delay commercial use until 2028.",
     ["battery", "2,000", "cheaper", "2028"], 40, "hard"),
    ("The team migrated the billing service from a monolith to three services. Deploy time dropped "
     "from 40 minutes to 8, but on-call pages rose 20 percent during the first month because of "
     "missing alerts, which have since been added.", ["billing", "8", "pages", "alerts"], 40, "hard"),
    ("Starting next week, the cafeteria will offer a vegetarian option every day and will stop "
     "selling bottled water to reduce plastic waste. Refillable bottles will be handed out free.",
     ["vegetarian", "bottled water", "refillable"], 30, "easy"),
    ("The museum's new exhibit on ancient maps opens Friday and runs for three months. Tickets "
     "are free for students, and guided tours run twice daily at 10am and 3pm.",
     ["maps", "friday", "students", "tours"], 30, "easy"),
    ("After a security audit, the company will require hardware keys for all administrator "
     "accounts by the end of the month. Password-only logins for admins will be disabled, and "
     "employees can pick up keys from IT.", ["hardware keys", "administrator", "disabled", "it"], 35, "medium"),
    ("Heavy rain caused flooding in the river valley, forcing 300 residents to evacuate. "
     "Shelters opened at two schools. Officials say water levels should drop by the weekend.",
     ["flooding", "300", "shelters", "weekend"], 30, "medium"),
    ("The startup raised 20 million dollars in a funding round led by two venture firms. "
     "It plans to hire 50 engineers and expand into Europe, though it has not yet turned a profit.",
     ["20 million", "50 engineers", "europe", "profit"], 35, "hard"),
    ("The airline will add direct flights between Denver and Lisbon three times a week from May. "
     "Introductory fares start at 399 dollars, and the route uses a newer, more fuel-efficient plane.",
     ["denver", "lisbon", "may", "399"], 35, "medium"),
    ("The school board approved a later start time of 8:45am for high schools, citing research on "
     "teen sleep. Bus schedules will change, and after-school sports will end 30 minutes later.",
     ["8:45", "sleep", "bus", "sports"], 35, "hard"),
]

FIRST = ["Ana", "Ben", "Chen", "Dara", "Eli", "Fatima", "Gus", "Hana", "Ivan", "Jae", "Kofi", "Lena"]
LAST = ["Okafor", "Silva", "Nguyen", "Kowalski", "Haddad", "Larsen", "Mehta", "Rossi", "Tanaka", "Diaz"]
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December"]


def build_tasks(seed: int = 7) -> list[Task]:
    rng = random.Random(seed)
    tasks: list[Task] = []

    # 1. sentiment classification
    for i, (text, label, diff) in enumerate(SENTIMENT):
        tasks.append(Task(
            f"sentiment-{i:02d}", "classification", diff,
            "Classify the sentiment of the review. Answer with exactly one word: positive, negative, or neutral.",
            text, label, "label", max_tokens=8,
            meta={"labels": ["positive", "negative", "neutral"]},
        ))

    # 2. ticket routing classification
    for i, (text, label, diff) in enumerate(TICKETS):
        tasks.append(Task(
            f"ticket-{i:02d}", "classification", diff,
            "Route the support message to one queue. Answer with exactly one word: billing, technical, account, or other.",
            text, label, "label", max_tokens=8,
            meta={"labels": ["billing", "technical", "account", "other"]},
        ))

    # 3. structured extraction
    schema = {
        "type": "object",
        "properties": {"name": {"type": "string"}, "date": {"type": "string"}, "amount": {"type": "number"}},
        "required": ["name", "date", "amount"],
    }
    for i in range(30):
        name = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
        month = rng.randrange(1, 13)
        day = rng.randrange(1, 28)
        amount = round(rng.uniform(10, 5000), 2)
        hard = i % 3 == 0
        if hard:
            other = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
            text = (f"Following up on the call with {other}: the payment of ${amount:,.2f} that "
                    f"{name} approved will be sent on {MONTHS[month - 1]} {day}, 2026, not the "
                    f"earlier draft amount of ${amount + 100:,.2f}.")
        else:
            text = f"{name} paid ${amount:,.2f} on {MONTHS[month - 1]} {day}, 2026."
        tasks.append(Task(
            f"extract-{i:02d}", "extraction", "hard" if hard else "easy",
            "Extract the payer's name, the payment date as YYYY-MM-DD, and the amount as a number. "
            'Reply with JSON only: {"name": ..., "date": ..., "amount": ...}',
            text,
            {"name": name, "date": f"2026-{month:02d}-{day:02d}", "amount": amount},
            "fields", max_tokens=96, format=schema,
        ))

    # 4. arithmetic reasoning
    for i in range(30):
        if i < 12:
            a, b = rng.randrange(12, 99), rng.randrange(3, 30)
            q = f"A crate holds {a} apples. How many apples are in {b} crates?"
            ans, diff = a * b, "easy"
        elif i < 22:
            a, b, c = rng.randrange(100, 900), rng.randrange(10, 60), rng.randrange(2, 9)
            q = (f"A shop has {a} items. It sells {b} items per day for {c} days, then receives "
                 f"a delivery that doubles what is left. How many items does it have now?")
            ans, diff = (a - b * c) * 2, "medium"
        else:
            p, r, n = rng.randrange(200, 2000), rng.choice([10, 20, 25, 50]), rng.randrange(2, 5)
            q = (f"A ticket costs ${p}. It is discounted by {r}% and then {n} people buy one each, "
                 f"splitting a ${n * 10} booking fee evenly. What does each person pay in total? "
                 "Give the number only.")
            ans, diff = round(p * (1 - r / 100) + 10, 2), "hard"
        tasks.append(Task(
            f"math-{i:02d}", "reasoning", diff,
            "Solve the problem. Think briefly, then end with a final line 'ANSWER: <number>'.",
            q, ans, "number", max_tokens=256,
        ))

    # 5. tool selection
    for i, (text, tool, diff) in enumerate(TOOL_SELECTION):
        tasks.append(Task(
            f"toolsel-{i:02d}", "tool_selection", diff,
            TOOLS_CATALOG + "\n\nWhich single tool best handles the request? Answer with the tool name only.",
            text, tool, "label", max_tokens=12,
            meta={"labels": ["calculator", "mock_search", "mock_create_ticket", "mock_send_notification"]},
        ))

    # 6. tool calling (arguments are executed by the real calculator tool)
    call_schema = {
        "type": "object",
        "properties": {
            "tool": {"type": "string"},
            "arguments": {"type": "object", "properties": {"expression": {"type": "string"}},
                          "required": ["expression"]},
        },
        "required": ["tool", "arguments"],
    }
    for i in range(20):
        a, b, c = rng.randrange(2, 400), rng.randrange(2, 60), rng.randrange(2, 25)
        if i % 2 == 0:
            text, value, diff = f"Add {a} and {b}, then multiply the result by {c}.", (a + b) * c, "easy"
        else:
            text, value, diff = (f"Take {a}, subtract {b} percent of it, then divide by {c}.",
                                 (a - a * b / 100) / c, "hard")
        tasks.append(Task(
            f"toolcall-{i:02d}", "tool_calling", diff,
            TOOLS_CATALOG + '\n\nCall the calculator. Reply with JSON only: '
            '{"tool": "calculator", "arguments": {"expression": "<arithmetic>"}}',
            text, round(value, 4), "tool_call", max_tokens=96, format=call_schema,
        ))

    # 7. JSON generation against a schema
    gen_schema = {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "priority": {"type": "string", "enum": ["low", "medium", "high"]},
            "tags": {"type": "array", "items": {"type": "string"}},
            "estimate_hours": {"type": "number"},
        },
        "required": ["title", "priority", "tags", "estimate_hours"],
        "additionalProperties": False,
    }
    topics = ["login page", "billing export", "search index", "mobile push", "audit log",
              "CSV import", "dark mode", "rate limiter", "email digest", "SSO"]
    for i in range(20):
        topic = topics[i % len(topics)]
        prio = rng.choice(["low", "medium", "high"])
        hours = rng.choice([2, 4, 6, 8, 12, 16])
        tags = sorted(rng.sample(["frontend", "backend", "infra", "security", "ux", "data"], 2))
        tasks.append(Task(
            f"jsongen-{i:02d}", "json_generation", "medium" if i % 2 else "easy",
            "Create a task record as JSON matching this schema exactly (no extra keys): "
            '{"title": string, "priority": "low"|"medium"|"high", "tags": [string], "estimate_hours": number}',
            f"Task: improve the {topic}. Priority {prio}. Tags: {tags[0]} and {tags[1]}. "
            f"Estimated effort {hours} hours.",
            {"priority": prio, "tags": tags, "estimate_hours": hours, "title_contains": topic.split()[0].lower()},
            "json_record", max_tokens=96, format=gen_schema, meta={"schema": gen_schema},
        ))

    # 8. summarization (keyword coverage + length limit)
    for i, (text, keywords, limit, diff) in enumerate(SUMMARIES):
        tasks.append(Task(
            f"summary-{i:02d}", "summarization", diff,
            f"Summarize the text in at most {limit} words. Keep the key facts.",
            text, {"keywords": keywords, "max_words": limit}, "summary", max_tokens=96,
        ))

    # 9. multi-step workflows run through the real engine (agent -> calculator -> answer)
    for i in range(12):
        units, price, tax = rng.randrange(3, 40), rng.randrange(5, 250), rng.choice([5, 8, 10, 20])
        text = (f"An order has {units} units at ${price} each, plus {tax}% sales tax. "
                "What is the order total?")
        tasks.append(Task(
            f"workflow-{i:02d}", "multi_step", "hard",
            "", text, round(units * price * (1 + tax / 100), 2), "workflow", max_tokens=96,
        ))

    # Stratified split: within each category, order by a stable hash; the first
    # 60% (former "explore") is tuning + dev, the rest "heldout" (unchanged).
    by_cat: dict[str, list[Task]] = {}
    for t in tasks:
        by_cat.setdefault(t.category, []).append(t)
    for group in by_cat.values():
        group.sort(key=lambda t: _hash(t.id))
        n_explore = round(len(group) * 0.6)
        n_tuning = round(len(group) * 0.45)
        for i, t in enumerate(group):
            t.split = "tuning" if i < n_tuning else "dev" if i < n_explore else "heldout"
    return tasks


def summary(tasks: list[Task]) -> dict[str, Any]:
    out: dict[str, Any] = {"total": len(tasks)}
    for t in tasks:
        c = out.setdefault(t.category, {"tuning": 0, "dev": 0, "heldout": 0})
        c[t.split] += 1
    return out
