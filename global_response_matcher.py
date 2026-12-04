import re
import unicodedata


WORD_ALIASES = {
    "catalog": "catalogue",
    "catalogs": "catalogue",
    "catalogues": "catalogue",
    "catelogue": "catalogue",
    "catologue": "catalogue",
    "catlogue": "catalogue",
    "brochure": "catalogue",
    "brochures": "catalogue",

    "videos": "video",
    "vedio": "video",
    "vedios": "video",

    "photos": "photo",
    "images": "photo",
    "image": "photo",
    "pictures": "photo",
    "picture": "photo",
    "pics": "photo",
    "pic": "photo",

    "locks": "lock",
    "switches": "switch",
    "curtains": "curtain",
    "sensors": "sensor",
    "products": "product",
}


CONTROL_MESSAGES = {
    "stop",
    "unsubscribe",
    "opt out",
    "optout",
    "cancel",
    "start",
    "not interested",
    "remove my number",
}


NEGATIVE_PATTERNS = (
    r"\bdo not\b",
    r"\bdon t\b",
    r"\bdont\b",
    r"\bno need\b",
    r"\bnot interested\b",
    r"\bnot required\b",
    r"\bstop sending\b",
    r"\bunsubscribe\b",
    r"\bvaddu\b",
    r"\bavaddhu\b",
    r"వద్దు",
)


PRODUCT_TERMS = {
    "door_lock": (
        "door lock",
        "smart lock",
        "digital lock",
        "fingerprint lock",
    ),

    "switchboard": (
        "switch",
        "switchboard",
        "switch board",
        "touch panel",
    ),

    "curtain": (
        "curtain",
        "curtain automation",
        "curtain motor",
    ),

    "gate": (
        "gate automation",
        "gate motor",
        "automatic gate",
    ),

    "pergola": (
        "pergola",
        "sunroom",
        "sun room",
    ),

    "sensor": (
        "sensor",
        "motion sensor",
    ),

    "video_doorbell": (
        "doorbell",
        "door bell",
        "video door phone",
    ),
}


def normalize_text(value):

    value = unicodedata.normalize(
        "NFKC",
        value or "",
    ).casefold()

    value = value.replace("’", "'")

    # Preserve Unicode letters and combining marks.
    # This also preserves Telugu characters.

    value = "".join(
        ch
        if unicodedata.category(ch)[0]
        in {"L", "N", "M"}
        else " "
        for ch in value
    )

    return " ".join(value.split())


def smart_normalize(value):

    text = normalize_text(value)

    words = [
        WORD_ALIASES.get(word, word)
        for word in text.split()
    ]

    return " ".join(words)


def contains_phrase(text, phrase):

    if not phrase:
        return False

    return f" {phrase} " in f" {text} "


def detect_product(message):

    text = smart_normalize(message)

    products = set()

    for category, phrases in PRODUCT_TERMS.items():

        for phrase in phrases:

            if contains_phrase(
                text,
                smart_normalize(phrase),
            ):

                products.add(category)

                break

    return sorted(products)


def detect_requested_types(message):

    text = smart_normalize(message)

    types = set()

    if contains_phrase(text, "catalogue"):
        types.add("document")

    # "Video doorbell" is a product name,
    # not necessarily a video request.

    media_text = re.sub(
        r"\bvideo door(?:bell| bell| phone)\b",
        "doorbell",
        text,
    )

    if (
        contains_phrase(media_text, "video")
        or contains_phrase(media_text, "watch demo")
    ):
        types.add("video")

    if contains_phrase(text, "photo"):
        types.add("image")

    return types


def match_global_response(
    message,
    rules,
    include_inactive=False,
):

    normalized = normalize_text(message)

    if not normalized:

        return {
            "matched": False,
            "reason": "empty_message",
        }

    if normalized in CONTROL_MESSAGES:

        return {
            "matched": False,
            "reason": "control_message",
        }

    if any(
        re.search(pattern, normalized)
        for pattern in NEGATIVE_PATTERNS
    ):

        return {
            "matched": False,
            "reason": "negative_request",
        }

    smart_text = smart_normalize(message)

    products = detect_product(message)

    requested_types = detect_requested_types(
        message
    )

    # Do not guess when customers request
    # several products or media types together.

    if len(products) > 1:

        return {
            "matched": False,
            "reason": "multiple_products",
            "products": products,
        }

    if len(requested_types) > 1:

        return {
            "matched": False,
            "reason": "multiple_response_types",
        }

    candidates = []

    for rule in rules:

        if (
            not include_inactive
            and not rule.get("active")
        ):
            continue

        category = rule.get(
            "product_category",
            "general",
        )

        response_type = rule.get(
            "response_type",
            "text",
        )

        if products and category != products[0]:
            continue

        if not products and category != "general":
            continue

        if (
            requested_types
            and response_type not in requested_types
        ):
            continue

        match_type = rule.get(
            "match_type",
            "phrase",
        )

        best_match = None

        for keyword in rule.get("keywords", []):

            if match_type == "smart":

                phrase = smart_normalize(keyword)
                target = smart_text

            else:

                phrase = normalize_text(keyword)
                target = normalized

            if not phrase:
                continue

            exact = target == phrase

            if match_type == "exact":
                matched = exact

            else:
                matched = contains_phrase(
                    target,
                    phrase,
                )

            if not matched:
                continue

            score = (
                1000 if exact else 500
            ) + len(phrase.split()) * 20

            if (
                best_match is None
                or score > best_match["score"]
            ):

                best_match = {
                    "keyword": keyword,
                    "score": score,
                }

        if best_match:

            candidates.append({
                "rule": rule,
                "keyword": best_match["keyword"],
                "score": best_match["score"],
                "priority": rule.get(
                    "priority",
                    100,
                ),
            })

    if not candidates:

        return {
            "matched": False,
            "reason": (
                "product_response_unavailable"
                if products
                else "no_matching_rule"
            ),
            "products": products,
        }

    candidates.sort(
        key=lambda item: (
            item["priority"],
            -item["score"],
        )
    )

    best = candidates[0]

    if len(candidates) > 1:

        second = candidates[1]

        if (
            best["priority"] == second["priority"]
            and best["score"] == second["score"]
        ):

            return {
                "matched": False,
                "reason": "ambiguous_match",
            }

    rule = best["rule"]

    return {
        "matched": True,
        "reason": "rule_matched",
        "rule_id": rule["id"],
        "rule_name": rule["name"],
        "matched_keyword": best["keyword"],
        "product_category": rule[
            "product_category"
        ],
        "response_type": rule[
            "response_type"
        ],
        "media_asset_id": rule.get(
            "media_asset_id"
        ),
        "reply": rule.get("reply", ""),
        "contact_tag": rule.get("contact_tag"),
        "handoff": rule.get("handoff", False),
        "salesperson_id": rule.get(
            "salesperson_id"
        ),
    }