"""Simple AI assisted B2B outreach drafts for a lead.

Small open models (for example Qwen 2.5 7B Instruct) cannot follow a long list of formatting rules reliably, so the
model only writes the short personal parts of a message (subject topic, opening question, connection or reference
line, value line) as a small JSON object. The fixed parts (greeting, sourced statistic, the five service lines, the
30 minute call to action and the signature) are assembled here, and the result is checked by validate_reply().
When the model's answer is missing or unusable, angle based fallback lines are used so a valid draft is still returned.
"""
import base64
from io import BytesIO
import json
import os
import random
import re
import unicodedata
from datetime import datetime
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import ai_email, local_ai, mailer
from app.database import get_db
from app.models import Lead, OutreachConversation
from app.security import acting_user, require_view
from app.services import get_or_404

router = APIRouter(tags=["AI Outreach"])

ANGLES = (
    "Assess AI readiness",
    "Build an AI Intelligence on existing solutions and processes",
    "Develop tailored AI solutions",
    "Modernize data foundations",
    "Scale AI securely across the enterprise",
)
SERVICE_BULLETS = ANGLES
SPAM_TERMS = ("free", "guarantee", "urgent", "act now", "100%", "revolutionary")
BULLET_PREFIX = "• "
STATS = (
    ("Gartner", "In January 2026 Gartner reported that at least 50% of generative AI projects had been abandoned after proof of concept, commonly because of poor data quality, weak risk controls, rising costs or unclear value.", "https://www.gartner.com/en/articles/genai-project-failure"),
    ("Gartner", "A Gartner survey found that 20% of AI use cases in infrastructure and operations failed outright, and 38% of leaders cited poor data quality or limited data availability as a direct cause of AI project failure.", "https://www.gartner.com/en/newsroom/press-releases/2026-04-07-gartner-says-artificial-intelligence-projects-in-infrastructure-and-operations-stall-ahead-of-meaningful-roi-returns"),
    ("IBM", "IBM reported in July 2026 that one in four malicious breaches were AI enabled and those breaches cost an average of $6 million.", "https://newsroom.ibm.com/2026-07-29-ibm-study-one-in-four-malicious-breaches-are-ai-enabled-costing-companies-6-million-on-average"),
    ("IBM", "IBM's 2026 Cost of a Data Breach Report put the global average breach cost at $4.99 million, a 12% increase over the prior year.", "https://www.ibm.com/reports/data-breach"),
    ("Gartner", "Gartner predicts that more than 40% of agentic AI projects will be cancelled by the end of 2027 because of cost, unclear value or inadequate risk controls.", "https://www.gartner.com/en/articles/hype-cycle-for-artificial-intelligence"),
)
# The same facts, shorter, for LinkedIn messages (90 word limit). Each keeps its named source and impact figure.
SHORT_STATS = (
    "Gartner reports at least 50% of generative AI projects are abandoned after proof of concept.",
    "Gartner found 20% of AI use cases in infrastructure and operations failed outright.",
    "IBM found one in four malicious breaches are AI enabled, costing $6 million on average.",
    "IBM puts the average data breach cost at $4.99 million, up 12% in a year.",
    "Gartner predicts more than 40% of agentic AI projects will be cancelled by the end of 2027.",
)

# Fallback lines per angle, used when the model's piece is missing or breaks a rule.
OPENINGS = {
    ANGLES[0]: (
        "How are you assessing AI readiness across the workflows you oversee?",
        "What would help your team gauge AI readiness before expanding its current use?",
        "Where are the biggest readiness gaps in the AI workflows your team manages?",
    ),
    ANGLES[1]: (
        "How do you map the AI tools and processes already in use across your team?",
        "Which existing systems are hardest to connect to your AI plans?",
        "Where could a clearer view of current AI processes help your team most?",
    ),
    ANGLES[2]: (
        "Which business workflow would benefit most from an AI solution tailored to your team?",
        "Where could a tailored AI solution support the goals you own?",
        "What part of your team's process is the best candidate for tailored AI support?",
    ),
    ANGLES[3]: (
        "How prepared are your data foundations for the AI work your team is planning?",
        "What data quality gaps most affect the AI outcomes your team needs?",
        "Where would stronger data foundations make AI more useful in your area?",
    ),
    ANGLES[4]: (
        "How are you evaluating security as AI use expands across your organization?",
        "Which controls matter most as your team scales AI into core workflows?",
        "Where do you see the greatest governance challenge in expanding enterprise AI?",
    ),
}
VALUE_LINES = {
    ANGLES[0]: "We help leaders see where AI can add value today and what needs to be in place first.",
    ANGLES[1]: "We help teams build AI on the systems and processes they already run, instead of starting over.",
    ANGLES[2]: "We design and build AI solutions around the specific workflows your team owns.",
    ANGLES[3]: "We help teams modernize the data that every AI project depends on.",
    ANGLES[4]: "We help organizations scale AI with the security, governance and controls it needs.",
}
# Shorter value lines for LinkedIn (90 words): a long one is swapped for these, so a message always keeps its one
# value point instead of losing it.
SHORT_VALUE_LINES = {
    ANGLES[0]: "We help teams see where AI fits first.",
    ANGLES[1]: "We build AI on the systems you already run.",
    ANGLES[2]: "We build AI around your own workflows.",
    ANGLES[3]: "We modernize the data AI depends on.",
    ANGLES[4]: "We help scale AI with the right controls.",
}
# How a follow up email's subject refers back to the first email; one is picked at random each run.
FOLLOW_UP_OPENERS = ("One quick thought on", "A follow up idea on", "Another angle on", "One more idea on",
                     "A quick note on", "A new perspective on")
TOPICS = {
    ANGLES[0]: "AI readiness",
    ANGLES[1]: "AI built into your existing systems",
    ANGLES[2]: "tailored AI solutions",
    ANGLES[3]: "modern data foundations",
    ANGLES[4]: "secure enterprise AI",
}
SUBJECT_SUFFIXES = ("AI readiness", "AI planning", "AI governance", "data foundations", "AI strategy",
                    "responsible AI", "enterprise AI", "AI adoption", "AI operations", "AI value")

PIECE_FIELDS = {
    "AI1": ("subject_topic", "opening_question", "value_line"),
    "AI2": ("reference_line", "value_line"),
    "AI3": ("connection_line", "value_line"),
    "AI4": ("reference_line", "value_line"),
}
PROFILE_FIELDS = ("full_name", "job_title", "company", "company_website")

STAT_LIKE = re.compile(r"\d[\d,.]*\s?%|\$\s?\d|\bpercent\b|\b(?:gartner|ibm|mckinsey|forrester|idc|deloitte|accenture|pwc)\b", re.I)
MEETING = re.compile(r"\b(?:\d+\s*minutes?|meeting|call|chat|conversation|schedule|book a|let'?s|let us|would you be open|"
                     r"are you available|this week|next week)\b", re.I)
APOLOGY = re.compile(r"\b(?:sorry|apolog\w*)\b", re.I)
GREETING = re.compile(r"^(?:hi|hello|hey|dear|greetings)\b[^,.!?]*[,.!:]?\s*", re.I)
SIGNOFF = re.compile(r"^(?:best|regards|best regards|kind regards|sincerely|thanks|thank you|cheers)\W*$", re.I)
# What each angle is about: told to the model, and used to check that the opening question stays on the angle.
ANGLE_HINTS = {
    ANGLES[0]: "how ready their team, data and processes are for AI",
    ANGLES[1]: "adding AI to the systems, tools and processes they already run",
    ANGLES[2]: "AI built for their specific workflows and use cases",
    ANGLES[3]: "the quality, structure and platforms of their data",
    ANGLES[4]: "growing AI use safely, with security, governance and controls",
}
ANGLE_WORDS = {
    ANGLES[0]: re.compile(r"\b(?:read(?:y|iness)|prepar\w*|assess\w*|evaluat\w*|gaps?|maturity|gaug\w*|"
                          r"foundation\w*|start\w*|adopt\w*)\b", re.I),
    ANGLES[1]: re.compile(r"\b(?:existing|current\w*|legacy|already|systems?|tools?|processes|workflows?|"
                          r"platforms?|stack|integrat\w*|connect\w*)\b", re.I),
    ANGLES[2]: re.compile(r"\b(?:tailor\w*|custom\w*|specific|bespoke|use cases?|workflows?|build\w*|"
                          r"design\w*|fit)\b", re.I),
    ANGLES[3]: re.compile(r"\b(?:data\w*|quality|pipelines?|platforms?|warehous\w*|lakes?|foundations?|"
                          r"records?|sources?)\b", re.I),
    ANGLES[4]: re.compile(r"\b(?:secur\w*|safe\w*|govern\w*|risks?|controls?|complian\w*|scal\w*|"
                          r"enterprise|threats?|protect\w*|trust\w*)\b", re.I),
}
REFERENCE_WORDS = re.compile(r"\b(?:earlier|previous|last|recent|following up|follow up|my note|my message|my email|"
                             r"reached out|wrote|sent)\b", re.I)


class Generate(BaseModel):
    lead_id: int | None = Field(default=None, gt=0)
    command_code: str = Field(pattern="^AI[1-4]$")
    timezone: str = Field(default="UTC", max_length=80)
    selected_angle: str | None = Field(default=None, max_length=100)
    linkedin_profile_data: str = Field(default="", max_length=12000)
    linkedin_url: str = Field(default="", max_length=300)
    prospect_name: str = Field(default="", max_length=200)
    prospect_first_name: str = Field(default="", max_length=100)
    prospect_title: str = Field(default="", max_length=200)
    prospect_company: str = Field(default="", max_length=200)
    company_domain: str = Field(default="", max_length=255)
    used_stats: list[int] = Field(default_factory=list, max_length=100)
    previous_message: str = Field(default="", max_length=5000)
    previous_angle: str = Field(default="", max_length=100)
    regenerate: bool = False  # redo one draft (e.g. after the company website was added): same angle, no rotation
    previous_subject: str = Field(default="", max_length=255)
    previous_opening: str = Field(default="", max_length=500)
    sender_name: str = Field(default="", max_length=120)
    sender_company: str = Field(default="", max_length=200)
    linkedin_screenshot: str = Field(default="", max_length=7_000_000)
    screenshot_mime: str = Field(default="image/png", pattern="^image/(png|jpeg|webp)$")


def local_day(timezone: str) -> str:
    return datetime.now(ZoneInfo(timezone)).strftime("%A")


# Which prospects each statistic suits (same order as STATS), so the statistic is relevant to the person's profile.
STAT_KEYWORDS = (
    ("generative", "genai", "gen ai", "ai", "artificial intelligence", "machine learning", "ml", "analytics", "data",
     "digital", "transformation", "innovation", "strategy", "product"),
    ("infrastructure", "operations", "it", "cloud", "devops", "sre", "network", "systems", "platform", "engineering",
     "technology", "data quality", "architect"),
    ("security", "cyber", "cybersecurity", "infosec", "ciso", "threat", "soc", "risk", "fraud", "identity"),
    ("security", "privacy", "compliance", "risk", "governance", "audit", "legal", "finance", "cfo", "data protection",
     "insurance", "bank", "banking", "healthcare"),
    ("agentic", "agent", "agents", "automation", "rpa", "chatbot", "product", "ceo", "cto", "founder", "innovation",
     "cost", "procurement"),
)


def stat_relevance(index: int, title: str, profile_text: str) -> int:
    """Title words count three times as much as words elsewhere in the profile."""
    score = 0
    for keyword in STAT_KEYWORDS[index]:
        pattern = rf"(?<!\w){re.escape(keyword)}(?!\w)"
        score += 3 * bool(re.search(pattern, title, re.I)) + bool(re.search(pattern, profile_text, re.I))
    return score


def choose_stat(used: list[int], title: str = "", profile_text: str = "",
                recent: list[int] | tuple[int, ...] = ()) -> tuple[int, tuple[str, str, str]]:
    """The most relevant statistic not used yet for this prospect. When all have been used, any but the last one
    (rules: change every run, never repeat while unused ones remain). Ties keep the list or rotation order.
    recent: statistics used in the user's latest runs for other prospects, newest first. They are skipped while
    others remain, so the statistic changes from run to run across prospects too."""
    last = used[-1] if used and 0 <= used[-1] < len(STATS) else -1
    unused = [i for i in range(len(STATS)) if i not in used]
    candidates = unused or [(last + step) % len(STATS) for step in range(1, len(STATS))]
    fresh = [i for i in candidates if i not in recent]
    candidates = fresh or candidates
    best = max(candidates, key=lambda i: (stat_relevance(i, title, profile_text), -candidates.index(i)))
    return best, STATS[best]


def without_dashes(text: str) -> str:
    text = "".join(" " if unicodedata.category(char) == "Pd" or char in ("−", "­") else char for char in text or "")
    return re.sub(r"[ \t]{2,}", " ", text).strip()


def request_context(lead: Lead | None, data: Generate, stat: tuple[str, str, str], day: str, angle: str) -> dict:
    website = (lead.company_website if lead else "") or ""
    host = urlparse(website if website.startswith(("http://", "https://")) else f"https://{website}" if website else "").hostname or ""
    name = without_dashes(data.prospect_name or (lead.name if lead else "") or "")
    first_name = without_dashes(data.prospect_first_name or (lead.first_name if lead else "") or "") or first_name_of(name)
    title = without_dashes(data.prospect_title or (lead.title if lead else "") or "")
    company = without_dashes(data.prospect_company or (lead.company if lead else "") or "")
    domain = (data.company_domain or host).strip().lower().removeprefix("www.")
    return {
        "command_code": data.command_code,
        "current_day": day,
        "prospect_profile": {
            "name": name,
            "first_name": first_name,
            "job_title": title,
            "company": company,
            "company_domain": domain,
            "industry": (lead.industry if lead else "") or "",
            "linkedin_url": data.linkedin_url or (lead.linkedin_url if lead else "") or "",
            "linkedin_profile_data": data.linkedin_profile_data,
        },
        "angle_to_use": angle,
        "statistic": {"source": stat[0], "fact": stat[1], "source_url": stat[2]},
        "previously_used_stats": [STATS[i][1] for i in data.used_stats if 0 <= i < len(STATS)],
        "previous_message": data.previous_message,
        "no_unused_stats_remain": all(i in data.used_stats for i in range(len(STATS))),
        "profile_screenshot_attached": bool(data.linkedin_screenshot),
        "previous_angle": data.previous_angle,
        "previous_subject": data.previous_subject,
        "previous_opening": data.previous_opening,
        "sender_name": data.sender_name,
        "sender_company": data.sender_company,
        "service_bullets": SERVICE_BULLETS,
        "cta_week_phrase": "next week" if day in ("Thursday", "Friday") else "this week or next",
        "word_limit": 180 if data.command_code in ("AI1", "AI2") else 90,
    }


def extract_screenshot_text(image_bytes: bytes) -> str:
    """Extract visible LinkedIn profile text locally so text-only models can use screenshots."""
    try:
        from PIL import Image, ImageOps
        import pytesseract
    except ImportError:
        raise HTTPException(503, "Screenshot text extraction is unavailable. Ask your administrator to rebuild the API.") from None

    try:
        with Image.open(BytesIO(image_bytes)) as source:
            if source.width * source.height > 36_000_000:
                raise HTTPException(422, "The profile screenshot is too large to read. Use a smaller screenshot.")
            image = ImageOps.autocontrast(source.convert("L"))
            if image.width < 1600:
                ratio = min(1.7, 3000 / image.width, 6000 / image.height)
                if ratio > 1:
                    image = image.resize((int(image.width * ratio), int(image.height * ratio)))
            text = pytesseract.image_to_string(image, lang="eng", config="--psm 6")
    except HTTPException:
        raise
    except pytesseract.TesseractNotFoundError:
        raise HTTPException(503, "Screenshot text extraction is unavailable. Ask your administrator to rebuild the API.") from None
    except Exception:
        raise HTTPException(422, "The profile screenshot could not be read. Paste the LinkedIn profile text or use a clearer screenshot.") from None

    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not text:
        raise HTTPException(422, "No readable profile text was found in the screenshot. Paste the LinkedIn profile text or use a clearer screenshot.")
    return text[:10000]


# ---------- prospect details from pasted LinkedIn text ----------

HONORIFICS = {"dr", "mr", "mrs", "ms", "miss", "prof", "sir"}
NOISE_LINE = re.compile(r"^(?:contact info|message|follow|connect|more|about|experience|education|skills|activity|"
                        r"featured|interests|licenses.*|open to.*|.*\b(?:connections|followers|mutual)\b.*)$", re.I)
FREE_MAIL = {"gmail.com", "googlemail.com", "yahoo.com", "outlook.com", "hotmail.com", "icloud.com", "aol.com",
             "proton.me", "protonmail.com", "live.com", "msn.com", "me.com"}
SKIP_DOMAINS = ("linkedin.com", "lnkd.in")
COMMON_TLDS = {"com", "io", "ai", "co", "net", "org", "tech", "app", "dev", "in", "us", "uk", "ca", "au", "de", "fr",
               "nl", "sg", "biz", "info", "cloud", "solutions", "consulting", "global"}
DOMAIN_IN_TEXT = re.compile(r"(?<![\w@.-])(https?://|www\.)?((?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+([a-z]{2,24}))(?![\w-])", re.I)
EMAIL_IN_TEXT = re.compile(r"[\w.+-]+@((?:[a-z0-9-]+\.)+[a-z]{2,24})", re.I)


def first_name_of(name: str) -> str:
    parts = [part for part in re.split(r"\s+", name.strip()) if part]
    while parts and parts[0].casefold().rstrip(".") in HONORIFICS:
        parts.pop(0)
    return parts[0].strip(",.") if parts else ""


def normalized(text: str) -> str:
    return re.sub(r"\s+", " ", without_dashes(text)).strip().casefold()


def clean_domain(value: str) -> str:
    """A website typed by hand ("https://www.AQR.com/about") as a plain domain ("aqr.com"); "" when it isn't one."""
    host = re.sub(r"^[a-z][a-z0-9+.-]*://", "", (value or "").strip().lower()).split("/")[0].split("?")[0].split("#")[0]
    host = host.removeprefix("www.").strip(".")
    return host if re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host) else ""


def domain_from_text(text: str) -> str:
    for match in EMAIL_IN_TEXT.finditer(text):
        domain = match.group(1).lower()
        if domain not in FREE_MAIL and not domain.endswith(SKIP_DOMAINS):
            return domain
    for match in DOMAIN_IN_TEXT.finditer(text):
        explicit, domain, tld = match.group(1), match.group(2).lower().removeprefix("www."), match.group(3).lower()
        if domain.endswith(SKIP_DOMAINS) or domain in FREE_MAIL:
            continue
        if explicit or tld in COMMON_TLDS:
            return domain
    return ""


def profile_from_text(text: str) -> dict:
    """Best effort prospect details from pasted LinkedIn profile text, without a model."""
    lines = []
    for raw in (text or "").splitlines():
        line = re.sub(r"\s*[·•|]\s*(?:1st|2nd|3rd\+?|he/him|she/her|they/them)\b.*$", "", raw, flags=re.I)
        line = re.sub(r"\s*\((?:he|she|they)/\w+\)", "", line, flags=re.I).strip()
        if line:
            lines.append(line)
    found = {"full_name": "", "job_title": "", "company": "", "company_website": domain_from_text(text or "")}
    for line in lines[:5]:
        candidate = line.split(",")[0].strip()
        tokens = candidate.split()
        if (2 <= len(tokens) <= 4 and not NOISE_LINE.match(candidate)
                and all(token[:1].isupper() and re.fullmatch(r"[^\W\d_][\w'.]*", token) for token in tokens)):
            found["full_name"] = candidate
            break
    for line in lines[:15]:
        match = re.match(r"^(.{2,90}?)\s+(?:at|@)\s+([^|,·•]{2,90})", line)
        if match:
            found["job_title"], found["company"] = match.group(1).strip(), match.group(2).strip(" .")
            break
    if not found["job_title"]:
        heading = next((i for i, line in enumerate(lines) if line.casefold() == "experience"), None)
        if heading is not None and heading + 2 < len(lines):
            found["job_title"] = lines[heading + 1]
            found["company"] = re.split(r"\s*[·•|]\s*", lines[heading + 2])[0].strip()
    return found


async def extract_profile_with_model(profile_text: str) -> dict:
    """Prospect details read by the model. A value is kept only when it appears in the pasted text (no invented
    names, titles, companies or websites)."""
    instruction = (
        "Read this LinkedIn profile text and find the person's details.\n"
        f'PROFILE TEXT:\n"""\n{profile_text[:5000]}\n"""\n\n'
        "Return one JSON object with these keys:\n"
        '"full_name": the person\'s full name\n'
        '"job_title": their current job title\n'
        '"company": the company they work at now\n'
        '"company_website": the company website or domain, only if it is written in the text\n'
        "Copy each value exactly as written in the text. Use an empty string when a value is not in the text."
    )
    if ai_email.mode() == "sample":
        return {}
    try:
        reply = await ask_json(instruction, PROFILE_FIELDS, "outreach_profile", temperature=0, max_tokens=200)
    except ValueError:  # an unusable answer: the text based reading in fill_prospect() is used instead
        return {}
    except HTTPException as exc:
        if exc.status_code == 504:  # no answer: the text based reading is used, the draft itself is still tried
            return {}
        raise
    text = normalized(profile_text)
    kept = {}
    for field in PROFILE_FIELDS:
        value = reply.get(field, "").strip().strip(".")
        if field == "company_website":
            value = domain_from_text(value) if value else ""
        if value and len(value) <= 120 and normalized(value) in text and plausible(field, value):
            kept[field] = value
    return kept


def plausible(field: str, value: str) -> bool:
    """Screenshot text (OCR) also reads the phone's status bar and icons ("© <4 Mes S all @ 53%"): such noise is
    never used as a name, title or company."""
    if field == "company_website":
        return True
    if re.search(r"[©®™<>@%#{}\[\]=~^*_\\|]|\d{1,2}:\d{2}", value):
        return False
    letters = sum(char.isalpha() for char in value)
    if letters < 2 or letters / max(len(value.replace(" ", "")), 1) < 0.75:
        return False
    if field == "full_name" and (any(char.isdigit() for char in value) or not 1 <= len(value.split()) <= 5):
        return False
    words = re.findall(r"[^\W\d_]+", value)
    return bool(words) and sum(len(word) <= 2 for word in words) <= len(words) / 2  # not mostly 1 to 2 letter scraps


def tidy_name(name: str) -> str:
    """"ISHUPAL SINGH" or "ishupal singh" -> "Ishupal Singh"; mixed case names such as "McKenzie" stay as written."""
    return " ".join(word.capitalize() if word.isupper() or word.islower() else word for word in name.split())


async def fill_prospect(data: Generate, lead: Lead | None) -> None:
    """Fill missing prospect fields from the pasted profile text, so the draft can address the person by name and
    mention their title and company."""
    profile_text = data.linkedin_profile_data.strip()
    if not profile_text:
        return
    known = {
        "full_name": data.prospect_name or (lead.name if lead else "") or "",
        "job_title": data.prospect_title or (lead.title if lead else "") or "",
        "company": data.prospect_company or (lead.company if lead else "") or "",
        "company_website": data.company_domain or (lead.company_website if lead else "") or "",
    }
    if not known["company_website"] and domain_from_text(profile_text):  # a website typed with the profile
        data.company_domain = known["company_website"] = domain_from_text(profile_text)
    # name and title are enough: some profiles show no current company, and asking again would not find one
    if known["full_name"] and known["job_title"]:
        return
    from_model = await extract_profile_with_model(profile_text)
    from_text = profile_from_text(profile_text)
    from_text = {field: value for field, value in from_text.items() if value and plausible(field, value)}
    found = {field: from_model.get(field) or from_text.get(field) or "" for field in PROFILE_FIELDS}
    if not known["full_name"] and found["full_name"]:
        data.prospect_name = tidy_name(found["full_name"])
    if not data.prospect_first_name and not (lead and lead.first_name) and (data.prospect_name or known["full_name"]):
        data.prospect_first_name = first_name_of(data.prospect_name or known["full_name"])
    if not known["job_title"] and found["job_title"]:
        data.prospect_title = found["job_title"]
    if not known["company"] and found["company"]:
        data.prospect_company = found["company"]
    if not known["company_website"] and found["company_website"]:
        data.company_domain = found["company_website"]


# ---------- the model writes the short personal pieces ----------

def piece_help(field: str, context: dict) -> str:
    is_email = context["command_code"] in ("AI1", "AI2")
    company = context["sender_company"] or "we"
    return {
        "subject_topic": "2 to 5 words naming the topic of the email, based on the angle. No names, no company.",
        "opening_question": "one sharp industry question to this person about a real challenge in their role, and it "
                            f"must be about this angle: {context['angle_to_use']} ({ANGLE_HINTS[context['angle_to_use']]}). "
                            "One sentence, under 25 words, ending with a question mark.",
        "reference_line": "one sentence that starts by referring to my earlier message (for example 'Following up "
                          "on my earlier note') and leads into the new angle. Do not apologize. Under 20 words.",
        "connection_line": "one short sentence giving a natural reason to connect, mentioning something specific "
                           "from their profile. Under 20 words.",
        "value_line": f"one sentence on how {company} can help this person with the angle, tied to their role. "
                      f"Under {28 if is_email else 16} words.",
    }[field]


def prompt_for(context: dict) -> str:
    command = context["command_code"]
    kind = {"AI1": "cold email", "AI2": "follow up email", "AI3": "LinkedIn connection message",
            "AI4": "LinkedIn follow up message"}[command]
    profile = context["prospect_profile"]
    fields = PIECE_FIELDS[command]
    lines = [
        f"You help write a short B2B sales {kind} ({command}). Write only the pieces listed at the end. "
        "The software adds the greeting, the statistic, the list of services, the meeting request and the signature, "
        "so never write any of those.",
        "",
        "PROSPECT",
        f"Name: {profile['name'] or 'unknown'}",
        f"Job title: {profile['job_title'] or 'unknown'}",
        f"Company: {profile['company'] or 'unknown'}",
    ]
    if profile.get("industry"):
        lines.append(f"Industry: {profile['industry']}")
    if profile.get("linkedin_profile_data"):
        lines += ["Profile text:", f'"""\n{profile["linkedin_profile_data"][:4000]}\n"""']
    lines += [
        "",
        f"SENDER COMPANY: {context['sender_company']}",
        f"ANGLE (the one topic to focus on): {context['angle_to_use']}",
        "Services the sender offers (for context only, do not list them): " + "; ".join(SERVICE_BULLETS),
    ]
    if command in ("AI2", "AI4") and context.get("previous_message"):
        lines += ["", "MY EARLIER MESSAGE:", f'"""\n{context["previous_message"][:1500]}\n"""']
    if command == "AI1" and (context.get("previous_subject") or context.get("previous_opening")):
        lines += ["", "Write something different from my last cold email to this person:"]
        if context.get("previous_subject"):
            lines.append(f"Last subject: {context['previous_subject']}")
        if context.get("previous_opening"):
            lines.append(f"Last opening question: {context['previous_opening']}")
    lines += [
        "",
        "RULES",
        'Talk to the prospect as "you". Use only facts from the profile text. Never invent facts, numbers or statistics.',
        "Plain, natural business English. No hyphens or dashes. Do not use the words: " + ", ".join(SPAM_TERMS) + ".",
        "No greeting, no sign off, no request for a meeting or call.",
        "",
        "Return one JSON object with exactly these keys, each a non empty string:",
        *[f'"{field}": {piece_help(field, context)}' for field in fields],
        "",
        "Format: {" + ", ".join(f'"{field}": "..."' for field in fields) + "}. No explanations.",
    ]
    return "\n".join(lines)


async def ask_json(instruction: str, fields: tuple[str, ...], purpose: str, *, temperature: float,
                   max_tokens: int = 400) -> dict:
    """One JSON request to the configured drafting model. Raises ValueError when the reply has no usable JSON."""
    cfg = ai_email
    mode = cfg.mode()
    if mode == "sample":
        raise HTTPException(503, "AI Outreach needs an AI model configured by your administrator.")
    local = mode in ("ollama", "openai_compatible")
    schema = {"type": "object", "properties": {field: {"type": "string"} for field in fields},
              "required": list(fields), "additionalProperties": False}
    if local:
        model_name = cfg.open_model()
        payload = {"model": model_name, "messages": cfg.local_messages(instruction, "Write the JSON object now."),
                   "stream": False, "think": False,
                   "options": {"num_ctx": local_ai.num_ctx(), "num_predict": max_tokens, "temperature": temperature}}
        # Qwen 2.5 OpenAI compatible servers often stall or fail on JSON schema constraints; the prompt asks for JSON.
        if not model_name.casefold().startswith("qwen2.5"):
            payload["format"] = schema
    else:
        payload = {"model": "gpt-4.1-mini", "store": False, "instructions": instruction,
                   "input": [{"role": "user", "content": [{"type": "input_text", "text": "Write the JSON object now."}]}],
                   "max_output_tokens": max_tokens * 2, "temperature": temperature,
                   "text": {"format": {"type": "json_schema", "name": purpose, "strict": True, "schema": schema}}}
    # Each answer takes about a second, so a request with no answer after OUTREACH_TIMEOUT_SECONDS is stuck on the
    # model server (for example a proxy sending every other request to a copy that never replies). It is sent again
    # instead of waiting minutes for it.
    attempts = max(1, outreach_int("OUTREACH_ATTEMPTS", 3))
    for attempt in range(attempts):
        try:
            raw = await cfg.provider_text(cfg.provider_endpoint(local), payload, cfg.api_key(), local, purpose,
                                          timeout=outreach_int("OUTREACH_TIMEOUT_SECONDS", 20))
            break
        except HTTPException as exc:
            if exc.detail == cfg.UNUSABLE:
                raise ValueError("unusable reply") from None
            if exc.status_code == 504 and attempt + 1 < attempts:
                continue
            if exc.status_code == 504:
                raise HTTPException(504, "The AI model server did not answer. Check that it is running, then try again.") from None
            raise
    try:
        reply = json.loads(local_ai.json_text(raw) if local else raw)
    except (ValueError, TypeError):
        raise ValueError("unusable reply") from None
    if not isinstance(reply, dict):
        raise ValueError("unusable reply")
    lowered = {str(key).strip().casefold(): value for key, value in reply.items()}
    return {field: lowered.get(field) if isinstance(lowered.get(field), str) else "" for field in fields}


def outreach_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except ValueError:
        return default


async def generate_with_model(context: dict) -> dict:
    """The model's raw pieces for this command (see PIECE_FIELDS)."""
    return await ask_json(prompt_for(context), PIECE_FIELDS[context["command_code"]], "outreach",
                          temperature=0.7, max_tokens=300)


def lower_first(line: str, context: dict | None = None) -> str:
    """Lowercase the first word after "Name, " unless it is a name, an acronym or "I"."""
    word = line.split(" ", 1)[0].strip(",.!?'")
    if not word or word == "I" or word.isupper() or not word[1:].islower():
        return line
    if context:
        profile = context["prospect_profile"]
        proper = " ".join(str(profile.get(key, "")) for key in ("name", "company", "job_title", "company_domain"))
        if word.casefold() in {w.casefold() for w in re.findall(r"[\w']+", proper)}:
            return line
    return line[:1].lower() + line[1:]


def with_name(first_name: str, line: str, context: dict | None = None) -> str:
    return f"{first_name}, {lower_first(line, context)}" if first_name else line


def clean_piece(value, context: dict, *, kind: str, max_words: int) -> str:
    """One model sentence made safe: no dashes or spam terms, no greeting, sign off, statistic, meeting request or
    apology. kind: "question" (one sentence ending with ?), "statement" (no question) or "any". Empty when unusable."""
    text = sanitize_generated_text(re.sub(r"\s+", " ", str(value or ""))).strip().strip("\"'“”").strip()
    text = re.sub(r"\s+([,.!?])", r"\1", re.sub(r"\s{2,}", " ", text))
    profile = context["prospect_profile"]
    text = GREETING.sub("", text)
    for name in (profile.get("name", ""), profile.get("first_name", "")):
        if name:
            text = re.sub(rf"^{re.escape(name)}\s*[,:!]\s*", "", text, flags=re.I)
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]
    sentences = [s for s in sentences
                 if not (STAT_LIKE.search(s) or MEETING.search(s) or APOLOGY.search(s) or SIGNOFF.match(s))]
    if kind == "question":
        sentences = [s for s in sentences if s.endswith("?")][:1]
    elif kind == "statement":
        sentences = [s for s in sentences if not s.endswith("?")][:2]
    else:
        sentences = sentences[:2]
    result = " ".join(sentences).strip()
    if not result or word_count(result) > max_words or re.search(r"[{}<>\[\]]|\.\.\.", result):
        return ""
    if result[-1] not in ".!?":
        result += "."
    return result[:1].upper() + result[1:]


def clean_reference(value, context: dict) -> str:
    """A follow up's first line must refer back to the earlier message."""
    line = clean_piece(value, context, kind="any", max_words=24)
    if line and not REFERENCE_WORDS.search(line):
        earlier = "email" if context["command_code"] == "AI2" else "message"
        line = f"Following up on my earlier {earlier}, {lower_first(line, context)}"
        if word_count(line) > 28:
            return ""
    return line


def clean_topic(value, context: dict) -> str:
    profile = context["prospect_profile"]
    text = sanitize_generated_text(str(value or ""))
    text = re.sub(r"[\"'“”‘’:;!?.,|()]+", " ", text)
    for known in (profile.get("company_domain"), profile.get("company"), profile.get("name"),
                  profile.get("first_name"), profile.get("job_title")):
        if known:
            text = re.sub(re.escape(known), " ", text, flags=re.I)
    text = re.sub(r"\b(?:re|fwd?|subject|follow(?:ing)? up(?: on)?)\b", " ", text, flags=re.I)
    text = re.sub(r"\s+", " ", text).strip()
    words = text.split()
    if not words or len(words) > 6 or STAT_LIKE.search(text):
        return ""
    return lower_first(text, context)


def model_pieces(raw: dict, context: dict) -> dict:
    is_email = context["command_code"] in ("AI1", "AI2")
    pieces = {}
    for field in PIECE_FIELDS[context["command_code"]]:
        value = raw.get(field, "")
        if field == "subject_topic":
            pieces[field] = clean_topic(value, context)
        elif field == "opening_question":
            question = clean_piece(value, context, kind="question", max_words=28)
            # off the angle (e.g. a security question on a "data foundations" run): asked again, then a fixed question
            pieces[field] = question if ANGLE_WORDS[context["angle_to_use"]].search(question) else ""
        elif field == "value_line":
            pieces[field] = clean_piece(value, context, kind="statement", max_words=32 if is_email else 18)
        elif field == "connection_line":
            pieces[field] = clean_piece(value, context, kind="statement", max_words=22)
        else:
            pieces[field] = clean_reference(value, context)
    return pieces


def fallback_pieces(context: dict) -> dict:
    angle = context["angle_to_use"]
    profile = context["prospect_profile"]
    previous = context.get("previous_opening", "").strip().casefold()
    first = profile.get("first_name", "")
    opening = next((q for q in OPENINGS[angle] if with_name(first, q).casefold() != previous), OPENINGS[angle][0])
    if profile.get("job_title") and profile.get("company"):
        connection = f"Your work as {profile['job_title']} at {profile['company']} caught my attention."
        if word_count(connection) > 18:
            connection = f"Your work at {profile['company']} caught my attention."
    elif profile.get("company"):
        connection = f"Your work at {profile['company']} caught my attention."
    else:
        connection = "Your profile caught my attention."
    reference = ("I wanted to follow up on my earlier email with a different idea."
                 if context["command_code"] == "AI2" else "Following up on my earlier message with one more thought.")
    return {"subject_topic": TOPICS[angle], "opening_question": opening, "reference_line": reference,
            "connection_line": connection, "value_line": VALUE_LINES[angle]}


# ---------- assembly ----------

ROLE_WORDS = r"(?:vice\s+president|svp|evp|avp|vp|director|head|manager|lead|leader|chief|principal|senior|sr|" \
             r"executive|group|global|regional|associate|assistant|deputy|general)"
ROLE_PREFIX = re.compile(rf"^(?:{ROLE_WORDS}\.?(?:\s+|\s*,\s*))+(?:of|for)?\s*", re.I)
ROLE_SUFFIX = re.compile(r"\s+(?:officer|manager|director|lead|leader|head|president|vp|engineer|architect|analyst|"
                         r"specialist|consultant|administrator|executive)$", re.I)
EXEC_WORDS = {"founder", "cofounder", "owner", "partner", "president", "ceo", "cto", "cio", "cfo", "coo", "cmo",
              "ciso", "cdo", "chairman", "chair"}


def title_core(title: str) -> str:
    return re.split(r"\s*(?:[|,/·•(]|\bat\b|@)\s*", title or "", maxsplit=1)[0].strip()


def role_area(title: str) -> str:
    """The function a title leads: "Director of IT Infrastructure" -> "IT Infrastructure"."""
    area = re.split(r"\s*(?:[|/·•(]|\bat\b|@)\s*", title or "", maxsplit=1)[0].strip()  # "VP, Engineering" stays whole
    area = ROLE_PREFIX.sub("", area).strip(" ,")
    area = area.split(",")[0].strip()
    area = ROLE_SUFFIX.sub("", area).strip(" ,")
    words = [word.casefold() for word in re.findall(r"\w+", area) if word.casefold() != "and"]
    # "Enterprise CISO" or "Founder & CEO" is a person, not a team: the subject says "for the Enterprise CISO" instead
    if not area or any(word in EXEC_WORDS for word in words) or len(area.split()) > 4:
        return ""
    if not any(len(word) > 2 for word in re.findall(r"\w+", area)):
        return ""
    return area


def cold_subject(topic: str, profile: dict) -> str:
    where = profile.get("company_domain") or profile.get("company") or ""
    area, core = role_area(profile.get("job_title", "")), title_core(profile.get("job_title", ""))
    if area:
        phrase = f"{topic} for your {area} team"
    elif core:
        phrase = f"{topic} for the {core}"
    else:
        phrase = topic
    phrase = phrase[:1].upper() + phrase[1:]
    return f"{where}: {phrase}" if where else phrase


def compose(pieces: dict, context: dict, stat_id: int, stat: tuple[str, str, str], drop: tuple[str, ...] = ()) -> tuple[str, str]:
    command = context["command_code"]
    profile = context["prospect_profile"]
    first = profile.get("first_name", "")
    is_email = command in ("AI1", "AI2")
    fact = stat[1] if is_email else SHORT_STATS[stat_id]
    angle = context["angle_to_use"]
    value = "" if "value_line" in drop else pieces.get("value_line", "")
    if "short_value" in drop:  # LinkedIn: keep the one value point, in fewer words
        value = SHORT_VALUE_LINES[angle]
    bullets = "\n".join(f"{BULLET_PREFIX}{service}" for service in SERVICE_BULLETS)
    if is_email and "lead_in" not in drop:
        bullets = "Where we typically help:\n" + bullets
    cta = (f"Open to a 30 minute conversation {context['cta_week_phrase']}?" if "short_cta" in drop
           else f"Would you be open to a 30 minute conversation {context['cta_week_phrase']}?")
    signature = f"Best,\n{context['sender_name'].strip()}\n{context['sender_company'].strip()}"
    subject = ""
    if command == "AI1":
        subject = cold_subject(pieces["subject_topic"], profile)
        opening = with_name(first, pieces["opening_question"], context)
        subject, opening = ensure_cold_email_variation(subject, opening, context)
        paragraphs = [opening, fact, value, bullets, cta, signature]
    elif command == "AI2":
        # refers back to the first email, with the company domain and job title like the cold email's subject
        opener = context.get("follow_up_opener") or FOLLOW_UP_OPENERS[0]
        subject = cold_subject(f"{opener} {TOPICS[angle]}", profile)
        paragraphs = [f"Hi {first}," if first else "Hi,", pieces["reference_line"], fact, value, bullets, cta, signature]
    elif command == "AI3":
        line = "Good to connect here." if "short_link" in drop else pieces["connection_line"]
        paragraphs = [with_name(first, line, context), " ".join(p for p in (fact, value) if p),
                      bullets, cta, signature]
    else:
        line = "Following up on my earlier message." if "short_link" in drop else pieces["reference_line"]
        paragraphs = [with_name(first, line, context), " ".join(p for p in (fact, value) if p),
                      bullets, cta, signature]
    body = "\n\n".join(p for p in paragraphs if p)
    return subject, body


def build_message(pieces: dict, context: dict, stat_id: int, stat: tuple[str, str, str]) -> tuple[str, str]:
    """The message, shortened when needed to stay under the word limit."""
    subject, body = "", ""
    if context["command_code"] in ("AI1", "AI2"):
        steps = ((), ("lead_in",), ("lead_in", "value_line"))
    else:  # LinkedIn: shorten the parts, never drop the one value point
        steps = ((), ("short_cta",), ("short_cta", "short_value"), ("short_cta", "short_value", "short_link"))
    for drop in steps:
        subject, body = compose(pieces, context, stat_id, stat, drop)
        if word_count(f"{subject}\n{body}") < context["word_limit"]:
            break
    return subject, body


# ---------- final checks (kept strict: they guard every draft) ----------

def word_count(text: str) -> int:
    return len(re.findall(r"\b[\w']+\b", text or ""))


def impact_figure(fact: str) -> str | None:
    values = re.findall(r"\$?[\d,.]+%?", fact)
    return next((value.rstrip(".,") for value in values if not re.fullmatch(r"20\d{2}", value)), None)


def validate_reply(reply: dict, context: dict, stat: tuple[str, str, str]) -> tuple[str, str]:
    subject = (reply.get("subject") or "").strip()
    body = (reply.get("body") or "").strip()
    command = context["command_code"]
    text = f"{subject}\n{body}"
    domain = context["prospect_profile"].get("company_domain", "")
    dash_text = text.replace(domain, "") if domain else text  # a real domain may contain a hyphen
    if any(unicodedata.category(char) == "Pd" or char in ("−", "­") for char in dash_text):
        raise ValueError("The subject and body must not contain hyphens or dash characters.")
    if any(re.search(rf"(?<!\w){re.escape(term)}(?!\w)", text, re.I) for term in SPAM_TERMS):
        raise ValueError("The message contains a blocked spam term.")
    is_email = command in ("AI1", "AI2")
    if is_email != bool(subject):
        raise ValueError("Emails need a subject. LinkedIn messages must not have one.")
    if word_count(text) >= context["word_limit"]:
        raise ValueError(f"The message must be under {context['word_limit']} words.")
    bullets = [line[len(BULLET_PREFIX):].strip() for line in body.splitlines() if line.startswith(BULLET_PREFIX)]
    if bullets != list(SERVICE_BULLETS):
        raise ValueError("Include the five approved service bullets exactly as supplied.")
    first_name = context["prospect_profile"]["first_name"]
    if first_name and not re.search(rf"(?<!\w){re.escape(first_name)}(?!\w)", body, re.I):
        raise ValueError("Address the prospect by their first name.")
    if not re.search(r"\b30\s+minutes?\b", body, re.I):
        raise ValueError("Ask for a 30 minute conversation.")
    signature = f"Best,\n{context['sender_name']}\n{context['sender_company']}"
    if not body.rstrip().endswith(signature):
        raise ValueError("End with the sender name and company.")
    if context["cta_week_phrase"].casefold() not in body.casefold():
        raise ValueError(f"Offer a conversation {context['cta_week_phrase']}.")
    source, fact, _ = stat
    figure = impact_figure(fact)
    if source.casefold() not in body.casefold() or (figure and figure.casefold() not in body.casefold()):
        raise ValueError("Include the supplied statistic, its named source and impact figure.")
    if command in ("AI2", "AI4") and APOLOGY.search(body):
        raise ValueError("Follow ups must not apologize.")
    if command == "AI1" and "?" not in body.splitlines()[0]:
        raise ValueError("Start the cold email with an industry question.")
    if command == "AI1":
        opening = body.splitlines()[0].strip().casefold()
        if opening == context["previous_opening"].strip().casefold() or subject.casefold() == context["previous_subject"].strip().casefold():
            raise ValueError("Change the subject and opening question from the previous cold email.")
        profile = context["prospect_profile"]
        title_words = [w for w in re.findall(r"[\w]+", profile["job_title"]) if len(w) > 2]
        company_domain = profile["company_domain"]
        if ((company_domain and company_domain.casefold() not in subject.casefold())
                or (title_words and not any(w.casefold() in subject.casefold() for w in title_words))):
            raise ValueError("The email subject must mention the company domain and a job title word.")
    return subject, body


def sanitize_generated_text(text: str) -> str:
    """Apply the no dash and no spam word rules consistently."""
    text = re.sub(r"\bAI[1-4]\b", "", text, flags=re.I)
    text = re.sub(r"\bact\s+now\b", "when convenient", text, flags=re.I)
    text = re.sub(r"100\s*%", "fully", text, flags=re.I)
    for term, replacement in (("free", "available"), ("guarantee", "assurance"),
                              ("urgent", "time sensitive"), ("revolutionary", "new")):
        text = re.sub(rf"\b{term}\b", replacement, text, flags=re.I)
    return "".join(" " if unicodedata.category(char) == "Pd" or char in ("−", "­") else char for char in text)


def ensure_cold_email_variation(subject: str, body: str, context: dict) -> tuple[str, str]:
    """Keep a cold email's subject and opening distinct from the previous run, with the domain and a title word in
    the subject and a question as the opening line."""
    if context["command_code"] != "AI1":
        return subject, body

    profile = context["prospect_profile"]
    previous_subject = context.get("previous_subject", "").strip().casefold()
    previous_opening = context.get("previous_opening", "").strip().casefold()
    first_name = profile.get("first_name", "").strip()
    title_words = [word for word in re.findall(r"[\w]+", profile.get("job_title", "")) if len(word) > 2]
    domain = profile.get("company_domain", "").strip()
    title_word = title_words[0] if title_words else ""

    subject = subject.strip()
    if domain and domain.casefold() not in subject.casefold():
        subject = f"{domain}: {subject}".strip(" :")
    if title_words and not any(word.casefold() in subject.casefold() for word in title_words):
        subject = f"{subject} for the {title_word}".strip()
    if subject.casefold() == previous_subject:
        prefix = " ".join(part for part in (domain, title_word) if part).strip()
        candidates = [f"{prefix} {suffix}".strip() for suffix in SUBJECT_SUFFIXES]
        subject = next((candidate for candidate in candidates if candidate.casefold() != previous_subject), candidates[0])
    if not subject:
        subject = f"{' '.join(part for part in (domain, title_word) if part)} AI readiness".strip()
        if not subject:
            subject = "A question about AI readiness"

    lines = body.splitlines()
    opening_index = next((i for i, line in enumerate(lines) if line.strip()), None)
    current_opening = lines[opening_index].strip() if opening_index is not None else ""
    rendered_opening = current_opening
    if first_name and not re.search(rf"(?<!\w){re.escape(first_name)}(?!\w)", rendered_opening, re.I):
        rendered_opening = with_name(first_name, rendered_opening, context)
    if not rendered_opening.endswith("?") or rendered_opening.casefold() == previous_opening:
        candidates = OPENINGS[context["angle_to_use"]]
        opening = next((with_name(first_name, candidate) for candidate in candidates
                        if with_name(first_name, candidate).casefold() != previous_opening),
                       with_name(first_name, candidates[0]))
        if opening_index is None:
            lines.insert(0, opening)
        else:
            lines[opening_index] = opening
        body = "\n".join(lines)
    elif opening_index is not None:
        lines[opening_index] = rendered_opening
        body = "\n".join(lines)
    return subject, body


# ---------- endpoint ----------

def recent_runs(db: Session, limit: int = 40) -> list[dict]:
    """The drafts in the user's saved chats, newest first: what earlier runs used (angle, statistic)."""
    states = db.scalars(select(OutreachConversation.state)
                        .where(OutreachConversation.user_id == acting_user().id)
                        .order_by(OutreachConversation.updated_at.desc()).limit(limit))
    runs = []
    for state in states:
        try:
            drafts = json.loads(state or "{}").get("drafts") or []
        except (ValueError, AttributeError):
            continue
        runs.extend(draft for draft in drafts if isinstance(draft, dict))
    return sorted(runs, key=lambda draft: str(draft.get("created_at") or ""), reverse=True)


@router.post("/api/outreach/generate")
async def generate(data: Generate, db: Session = Depends(get_db)):
    data.sender_name = data.sender_name.strip() or acting_user().full_name
    if data.sender_name.islower():  # "manimohan" signs as "Manimohan"; names typed with capitals stay as they are
        data.sender_name = tidy_name(data.sender_name)
    data.sender_company = data.sender_company.strip() or mailer.company_name()
    lead = get_or_404(db, Lead, data.lead_id, "lead") if data.lead_id else None
    if lead:
        require_view(lead.owner_id, "lead")
        if not lead.owner_id:
            raise HTTPException(400, "Assign this lead before generating outreach.")
    elif not data.linkedin_profile_data.strip() and not data.linkedin_screenshot:
        raise HTTPException(422, "Paste the prospect's LinkedIn profile text or a profile screenshot.")
    if not data.sender_name.strip() or not data.sender_company.strip():
        raise HTTPException(422, "Enter your name and company before generating outreach.")
    if data.command_code in ("AI2", "AI4") and not data.previous_message.strip():
        raise HTTPException(422, "Add the earlier message before generating a follow up.")
    try:
        ZoneInfo(data.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(422, "Choose a valid timezone.") from None
    day = local_day(data.timezone)
    angle = data.selected_angle or ANGLES[0]
    if angle not in ANGLES:
        raise HTTPException(422, "Choose one of the approved outreach angles.")
    data.company_domain = clean_domain(data.company_domain)
    if data.previous_angle and angle == data.previous_angle and not data.regenerate:
        angle = ANGLES[(ANGLES.index(angle) + 1) % len(ANGLES)]
    # A new prospect's first message continues the angle and statistic rotation from the user's earlier chats,
    # so ten prospects in a row don't all get the first angle and the same statistic.
    recent_stats: list[int] = []
    if not data.regenerate and not data.previous_angle and not data.used_stats:
        runs = recent_runs(db)
        last_angle = next((r["angle"] for r in runs if r.get("command_code") == data.command_code
                           and r.get("angle") in ANGLES), None)
        if last_angle:
            angle = ANGLES[(ANGLES.index(last_angle) + 1) % len(ANGLES)]
        # only the same message type counts: a cold email's statistic changes from the last cold emails, so a
        # security leader still gets a security statistic even if a LinkedIn message for someone else just used one
        for run in (r for r in runs if r.get("command_code") == data.command_code):
            stat_index = run.get("stat_id")
            if isinstance(stat_index, int) and 0 <= stat_index < len(STATS) and stat_index not in recent_stats:
                recent_stats.append(stat_index)
            if len(recent_stats) == 1:
                break
    screenshot_attached = bool(data.linkedin_screenshot)
    if data.linkedin_screenshot:
        try:
            image = base64.b64decode(data.linkedin_screenshot, validate=True)
        except (ValueError, base64.binascii.Error):
            raise HTTPException(422, "The pasted profile image could not be read.") from None
        valid_image = (
            data.screenshot_mime == "image/png" and image.startswith(b"\x89PNG\r\n\x1a\n")
            or data.screenshot_mime == "image/jpeg" and image.startswith(b"\xff\xd8\xff")
            or data.screenshot_mime == "image/webp" and image.startswith(b"RIFF") and image[8:12] == b"WEBP"
        )
        if not valid_image:
            raise HTTPException(422, "Paste a PNG, JPEG or WebP profile screenshot.")
        screenshot_text = extract_screenshot_text(image)
        profile_text = data.linkedin_profile_data.strip()
        data.linkedin_profile_data = (profile_text + "\n\nText extracted from the LinkedIn screenshot:\n" + screenshot_text).strip()
        # Keep the attachment marker for context, but never send the image to a text-only model.
        data.linkedin_screenshot = ""
    await fill_prospect(data, lead)
    if data.command_code == "AI1" and lead:
        profile = request_context(lead, data, STATS[0], day, angle)["prospect_profile"]
        if not profile["company_domain"] or not profile["job_title"]:
            raise HTTPException(422, "Add the company website and job title to this lead before creating a cold email.")
    stat_id, stat = choose_stat(
        data.used_stats,
        data.prospect_title or (lead.title if lead else "") or "",
        " ".join(filter(None, (data.linkedin_profile_data, lead.industry if lead else "", lead.company if lead else "",
                               data.prospect_company))),
        recent_stats,
    )
    context = request_context(lead, data, stat, day, angle)
    context["follow_up_opener"] = random.choice(FOLLOW_UP_OPENERS)
    context["profile_screenshot_attached"] = screenshot_attached
    context["linkedin_screenshot"] = ""
    context["screenshot_mime"] = data.screenshot_mime

    fallback = fallback_pieces(context)
    pieces = {field: "" for field in PIECE_FIELDS[data.command_code]}
    for _ in range(2):  # a second try only for pieces the first answer left unusable
        try:
            found = model_pieces(await generate_with_model(context), context)
        except ValueError:
            continue
        pieces = {field: pieces[field] or found.get(field, "") for field in pieces}
        if all(pieces.values()):
            break
    pieces = {field: value or fallback[field] for field, value in pieces.items()}

    last_error = None
    for candidate in (pieces, fallback):
        subject, body = build_message(candidate, context, stat_id, stat)
        try:
            subject, body = validate_reply({"subject": subject, "body": body}, context, stat)
            profile = context["prospect_profile"]
            # returned so the panel can send them with follow ups: no need to read the profile again
            prospect = {"name": profile["name"], "first_name": profile["first_name"], "title": profile["job_title"],
                        "company": profile["company"], "company_domain": profile["company_domain"]}
            notes = []  # rules the draft could not meet with the profile given, shown under the draft
            missing_site = data.command_code in ("AI1", "AI2") and not profile["company_domain"]
            if missing_site:
                notes.append("No company website was found, so the subject has no company domain"
                             + ("" if profile["company"] else " or company name")
                             + ". Enter it below and the draft updates by itself.")
            return {"subject": subject, "body": body, "stat_id": stat_id, "stat_source": stat[0], "angle": angle,
                    "prospect": prospect, "notes": notes, "missing_site": missing_site,
                    # the profile text used, including text read from a screenshot: a saved chat keeps it, so follow
                    # ups from the history need no screenshot again
                    "profile_text": data.linkedin_profile_data}
        except ValueError as exc:
            last_error = str(exc)
    raise HTTPException(502, f"The AI message did not meet the outreach rules: {last_error}")


# ---------- saved chats (history list): each user's own, searchable by person or company ----------

class ConversationIn(BaseModel):
    title: str = Field(default="", max_length=120)
    prospect_name: str = Field(default="", max_length=200)
    company: str = Field(default="", max_length=200)
    state: dict = Field(default_factory=dict)


class ConversationRename(BaseModel):
    title: str = Field(min_length=1, max_length=120)


MAX_STATE = 400_000  # characters of JSON: the profile text and every draft of one prospect fit easily


def conversation_title(data: ConversationIn) -> str:
    title = data.title.strip() or " · ".join(part for part in (data.prospect_name.strip(), data.company.strip()) if part)
    return (title or "LinkedIn profile")[:120]


def conversation_summary(item: OutreachConversation) -> dict:
    return {"id": item.id, "title": item.title, "prospect_name": item.prospect_name, "company": item.company,
            "created_at": item.created_at, "updated_at": item.updated_at}


def own_conversation(db: Session, conversation_id: int) -> OutreachConversation:
    item = db.get(OutreachConversation, conversation_id)
    if not item or item.user_id != acting_user().id:  # someone else's chat is "not found", never shown
        raise HTTPException(404, "Chat not found.")
    return item


def state_json(state: dict) -> str:
    text = json.dumps(state, ensure_ascii=False)
    if len(text) > MAX_STATE:
        raise HTTPException(413, "This chat is too long to save. Start a new chat for more drafts.")
    return text


@router.get("/api/outreach/conversations")
def list_conversations(q: str = "", db: Session = Depends(get_db)):
    query = select(OutreachConversation).where(OutreachConversation.user_id == acting_user().id)
    words = q.strip()[:100]
    if words:
        like = f"%{words}%"
        query = query.where(OutreachConversation.title.ilike(like) | OutreachConversation.prospect_name.ilike(like)
                            | OutreachConversation.company.ilike(like))
    rows = db.scalars(query.order_by(OutreachConversation.updated_at.desc(), OutreachConversation.id.desc()).limit(300))
    return [conversation_summary(item) for item in rows]


@router.get("/api/outreach/conversations/{conversation_id}")
def get_conversation(conversation_id: int, db: Session = Depends(get_db)):
    item = own_conversation(db, conversation_id)
    try:
        state = json.loads(item.state or "{}")
    except ValueError:
        state = {}
    return {**conversation_summary(item), "state": state if isinstance(state, dict) else {}}


@router.post("/api/outreach/conversations", status_code=201)
def create_conversation(data: ConversationIn, db: Session = Depends(get_db)):
    item = OutreachConversation(user_id=acting_user().id, title=conversation_title(data),
                                prospect_name=data.prospect_name.strip(), company=data.company.strip(),
                                state=state_json(data.state))
    db.add(item)
    db.commit()
    db.refresh(item)
    return conversation_summary(item)


@router.put("/api/outreach/conversations/{conversation_id}")
def save_conversation(conversation_id: int, data: ConversationIn, db: Session = Depends(get_db)):
    item = own_conversation(db, conversation_id)
    item.prospect_name, item.company = data.prospect_name.strip(), data.company.strip()
    if data.title.strip():
        item.title = conversation_title(data)
    item.state = state_json(data.state)
    item.updated_at = func.now()  # the database clock, as for new chats: the list stays in order
    db.commit()
    db.refresh(item)
    return conversation_summary(item)


@router.patch("/api/outreach/conversations/{conversation_id}")
def rename_conversation(conversation_id: int, data: ConversationRename, db: Session = Depends(get_db)):
    item = own_conversation(db, conversation_id)
    item.title = data.title.strip()[:120]
    db.commit()
    db.refresh(item)
    return conversation_summary(item)


@router.delete("/api/outreach/conversations/{conversation_id}", status_code=204)
def delete_conversation(conversation_id: int, db: Session = Depends(get_db)):
    db.delete(own_conversation(db, conversation_id))
    db.commit()
