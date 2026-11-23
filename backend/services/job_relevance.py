"""Conservative, explainable relevance checks for HireSense's technology feed."""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class RelevanceDecision:
    relevant: bool
    reason: str


TITLE_SIGNALS = {
    "software": r"\bsoftware\b",
    "software development": r"\bsoftware development\b",
    "developer": r"\b(developer|programmer|programming)\b",
    "computer science": r"\bcomputer science\b",
    "information technology": r"\b(information technology|IT (?:intern(?:ship)?|support|specialist|engineer|analyst|technician|developer)|technical support engineer)\b",
    "data engineering": r"\bdata engineer(?:ing)?\b",
    "data science": r"\bdata scien(?:ce|tist)\b",
    "cybersecurity": r"\b(cyber ?security|information security|security engineer)\b",
    "cloud": r"\bcloud\b",
    "devops": r"\bdevops\b",
    "platform/SRE": r"\b(platform engineer|site reliability|SRE)\b",
    "firmware/embedded": r"\b(firmware|embedded (?:software|systems?)|embedded engineer)\b",
    "web development": r"\b(web developer|web development)\b",
    "mobile development": r"\b(mobile developer|mobile development|android|ios developer)\b",
    "AI/ML": r"\b(artificial intelligence|machine learning|generative AI|large language model|LLM|NLP|AI(?:/ML)?|ML)(?: engineer| intern)?\b",
    "QA/software test": r"\b(quality assurance|software test|QA(?: engineer| intern)?|test automation)\b",
    "SDET": r"\bSDET\b",
    "application engineering": r"\b(application developer|application development|application engineer)\b",
    "full stack": r"\b(full[ -]?stack|front[ -]?end|back[ -]?end)\b",
    "database": r"\b(database|SQL developer)\b",
    "network engineering": r"\bnetwork engineer(?:ing)?\b",
    "technical systems": r"\bsystems engineer(?:ing)?\b",
    "technical solutions": r"\bsolutions engineer(?:ing)?\b",
    # Technology-adjacent roles: design, data analysis, product, IT operations,
    # hardware, and technical communication.
    "UX/UI design": r"\b(UX|UI|user experience|user interface|interaction design(?:er)?|product design(?:er)?|usability)\b",
    "digital design": (
        r"\b(graphic design(?:er)?|graphic artist|visual design(?:er)?|digital design(?:er)?|"
        r"web design(?:er)?|motion (?:design(?:er)?|graphics)|multimedia|animat(?:or|ion)|"
        r"3D (?:artist|modeler|modeling|design(?:er)?)|game (?:design(?:er)?|developer|artist)|"
        r"digital (?:media|content|production|artist)|video (?:edit(?:or|ing)|production|producer)|"
        r"content design(?:er)?|creative technolog(?:ist|y)|AR/VR|virtual reality|augmented reality)\b"
    ),
    "web platforms": r"\b(webmaster|web (?:content|producer|specialist|administrator)|WordPress|Shopify|e-?commerce (?:analyst|specialist|developer|coordinator))\b",
    "CAD/BIM": r"\b(CAD (?:designer|drafter|technician|specialist|engineer)|BIM|Revit|drafter|SolidWorks|digital twin)\b",
    "computational science": r"\b(bioinformatics|computational|scientific (?:programmer|computing)|research software|quantitative (?:analyst|developer|researcher))\b",
    "telecommunications": r"\b(telecom(?:munications)?|RF engineer(?:ing)?|wireless engineer(?:ing)?|5G)\b",
    "IT governance": r"\b(IT (?:audit|auditor|compliance|risk|governance)|GRC|technology risk|(?:cyber|information|IT|network|cloud|application) security|security (?:analyst|compliance|operations center)|SOC analyst)\b",
    "data analytics": (
        r"\b(data analy(?:st|sis|tics)|business intelligence|BI (?:analyst|developer|engineer)|"
        r"analytics engineer|reporting analyst|data visualization|data specialist|data annotat(?:or|ion))\b"
    ),
    "product/program management": r"\b(product management|product owner|technical program|product (?:intern|analyst|associate))\b",
    "IT operations": (
        r"\b(help ?desk|service desk|desktop support|technical support|tech support|"
        r"systems? administrat(?:or|ion)|sysadmin|network administrat(?:or|ion)|IT (?:operations|technician|associate|assistant|analyst))\b"
    ),
    "systems analysis": r"\b(systems analyst|business systems|ERP|salesforce|servicenow|SAP)\b",
    "computer/hardware engineering": (
        r"\b(computer engineer(?:ing)?|hardware engineer(?:ing)?|robotics|mechatronics|"
        r"automation engineer(?:ing)?|controls engineer(?:ing)?|semiconductor|chip design|FPGA|VLSI)\b"
    ),
    "technical writing": r"\b(technical writ(?:er|ing)|documentation specialist)\b",
    "GIS": r"\b(GIS|geospatial)\b",
    # Not healthcare/lab "technology" programs (pharmacy, surgical, radiologic, ...).
    "technology program": (
        r"(?<!pharmacy )(?<!surgical )(?<!radiologic )(?<!radiology )(?<!medical )(?<!laboratory )"
        r"(?<!veterinary )(?<!food )(?<!nuclear medicine )\b(?:technology|tech) "
        r"(?:intern(?:ship)?|analyst|associate|consultant|program|rotation|specialist)\b"
    ),
}

# Technology-adjacent title signals that outweigh the department a role sits in:
# "Marketing Graphic Designer" or "Marketing Data Analyst" is design/data work.
DEPARTMENT_OVERRIDE_SIGNALS = {"UX/UI design", "digital design", "data analytics", "web platforms"}
OVERRIDABLE_NEGATIVE_SIGNALS = {"marketing", "photography"}

DESCRIPTION_SIGNALS = {
    "software engineering": r"\bsoftware (?:engineer|engineering|developer|development)\b",
    "computer science": r"\bcomputer science\b",
    "information technology": r"\binformation technology\b",
    "data engineering/science": r"\bdata (?:engineer|engineering|science|scientist)\b",
    "cybersecurity": r"\b(cyber ?security|information security)\b",
    "cloud/devops": r"\b(cloud engineering|cloud infrastructure|devops)\b",
    "platform/SRE": r"\b(platform engineering|site reliability|SRE)\b",
    "firmware/embedded": r"\b(firmware|embedded software|embedded systems|microcontrollers?|RTOS)\b",
    "web/mobile": r"\b(web development|mobile development|android development|ios development)\b",
    "AI/ML": r"\b(artificial intelligence|machine learning|AI/ML)\b",
    "QA/software test": r"\b(quality assurance|software test|test automation)\b",
    "coding languages": r"\b(Python|JavaScript|TypeScript|Java|C\+\+|C#|\.NET|React|Node\.js)\b",
    "software delivery": r"\b(source control|Git|CI/CD|API development|API services|microservices|software lifecycle)\b",
    "database development": r"\b(database development|SQL development)\b",
    "design tools": r"\b(Figma|Adobe (?:Creative (?:Suite|Cloud)|Photoshop|Illustrator|InDesign|After Effects|XD)|Photoshop|Illustrator|InDesign|After Effects|Blender|Sketch app)\b",
    "UX practice": r"\b(user experience|UX research|wireframes?|prototyping|design systems?|usability testing)\b",
    "analytics tools": r"\b(Tableau|Power BI|Looker|data visualization|SQL queries)\b",
    "IT support": r"\b(help ?desk|Active Directory|ticketing system|troubleshoot(?:ing)? (?:hardware|software|network))\b",
}

HARD_NEGATIVE_TITLE_SIGNALS = {
    "photography": r"\bphotograph(?:y|er|ic)\b",
    "marketing": r"\bmarketing\b",
    "investment/finance": r"\b(investment|finance|financial analyst|wealth management)\b",
    "actuarial": r"\bactuarial\b",
    "sales": r"\bsales\b",
    "accounting": r"\baccount(?:ing|ant)\b",
    "human resources": r"\b(human resources|HR intern)\b",
    "recruiting": r"\b(recruit(?:er|ing)|talent acquisition)\b",
    "customer service": r"\b(customer service|customer support representative)\b",
    "operations": r"\b(?:business|store|warehouse|generic) operations\b",
    "supply chain": r"\bsupply chain\b",
}

CONDITIONAL_NEGATIVE_TITLE_SIGNALS = {
    "civil engineering": r"\bcivil engineer(?:ing)?\b",
    "field engineering": r"\bfield engineer(?:ing)?\b",
    "construction": r"\bconstruction\b",
    "mechanical engineering": r"\bmechanical engineer(?:ing)?\b",
    "manufacturing engineering": r"\bmanufacturing engineer(?:ing)?\b",
    "electrical engineering": r"\belectrical engineer(?:ing)?\b",
    "technician": r"\btechnician\b",
}

_SALES_ENGINEERING = re.compile(r"\b(?:sales engineer|solutions? consultant|pre[ -]?sales)\b", re.IGNORECASE)
_SOFTWARE_IN_TITLE = re.compile(
    r"\b(?:software|developer|firmware|embedded|devops|cloud|platform|SRE|data|machine learning|ML|AI|security|cyber|QA|SDET|automation)\b",
    re.IGNORECASE,
)


def _matches(patterns: dict[str, str], text: str) -> list[str]:
    return [name for name, pattern in patterns.items() if re.search(pattern, text, re.IGNORECASE)]


def assess_job_relevance(title: object, description: object = "") -> RelevanceDecision:
    title_text = " ".join(str(title or "").split())
    description_text = " ".join(str(description or "").split())
    if not title_text:
        return RelevanceDecision(False, "missing job title")

    hard_negative_matches = _matches(HARD_NEGATIVE_TITLE_SIGNALS, title_text)
    if hard_negative_matches:
        override = DEPARTMENT_OVERRIDE_SIGNALS & set(_matches(TITLE_SIGNALS, title_text))
        if not override or not set(hard_negative_matches) <= OVERRIDABLE_NEGATIVE_SIGNALS:
            return RelevanceDecision(False, f"unrelated title signal: {hard_negative_matches[0]}")

    if _SALES_ENGINEERING.search(title_text) and not _SOFTWARE_IN_TITLE.search(title_text):
        return RelevanceDecision(False, "primarily sales engineering title")

    title_matches = _matches(TITLE_SIGNALS, title_text)
    if title_matches:
        if "technical systems" in title_matches or "technical solutions" in title_matches:
            description_matches = _matches(DESCRIPTION_SIGNALS, description_text)
            if len(description_matches) < 2:
                return RelevanceDecision(False, "ambiguous engineering title lacks software evidence")
        return RelevanceDecision(True, f"technology title signal: {title_matches[0]}")

    conditional_negative_matches = _matches(CONDITIONAL_NEGATIVE_TITLE_SIGNALS, title_text)
    if conditional_negative_matches:
        return RelevanceDecision(False, f"unrelated title signal: {conditional_negative_matches[0]}")
    description_matches = _matches(DESCRIPTION_SIGNALS, description_text)
    if len(description_matches) >= 2:
        return RelevanceDecision(
            True,
            "technology description signals: " + ", ".join(description_matches[:3]),
        )
    return RelevanceDecision(False, "no clear software/computing relevance")
