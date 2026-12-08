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
    "pergolas": "pergola",
    "sunrooms": "sunroom",
    "switchboards": "switchboard",
    "doorbells": "doorbell",
    "motors": "motor",
    "gates": "gate",
    "demos": "demo",
    "photographs": "photo",
    "photograph": "photo",
    "pdfs": "pdf",
    "documents": "document",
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
    r"\bno catalogue\b",
    r"\bno catalog\b",
    r"\bno brochure\b",
    r"\bno video\b",
    r"\bno photos?\b",
    r"\bnever send\b",
    r"\bstop\b",
)


PRODUCT_TERMS = {
    "door_lock": (
        "door lock",
        "smart lock",
        "digital lock",
        "fingerprint lock",
        "biometric lock",
        "electronic lock",
    ),
    "switchboard": (
        "switch",
        "switchboard",
        "switch board",
        "touch panel",
        "touch switch",
        "smart switch",
    ),
    "curtain": (
        "curtain",
        "curtain automation",
        "curtain motor",
        "motorized curtain",
        "motorised curtain",
        "automatic curtain",
    ),
    "gate": (
        "gate",
        "gate automation",
        "gate motor",
        "automatic gate",
        "sliding gate",
        "swing gate",
    ),
    "pergola": (
        "pergola",
        "sunroom",
        "sun room",
    ),
    "sensor": (
        "sensor",
        "motion sensor",
        "presence sensor",
        "occupancy sensor",
        "pir sensor",
        "motion detector",
    ),
    "video_doorbell": (
        "doorbell",
        "door bell",
        "video door phone",
        "video doorbell",
        "vd p",
        "vdp",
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
        ch if unicodedata.category(ch)[0] in {"L", "N", "M"} else " " for ch in value
    )

    return " ".join(value.split())


def smart_normalize(value):

    text = normalize_text(value)

    words = [WORD_ALIASES.get(word, word) for word in text.split()]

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

    document_terms = (
        "catalogue",
        "pdf",
        "document",
    )

    if any(contains_phrase(text, term) for term in document_terms):
        types.add("document")

    # A video doorbell is a product,
    # not automatically a video request.

    media_text = re.sub(
        r"\bvideo door(?:bell| bell| phone)\b",
        "doorbell",
        text,
    )

    video_terms = (
        "video",
        "demo",
        "demonstration",
    )

    if any(contains_phrase(media_text, term) for term in video_terms):
        types.add("video")

    if contains_phrase(text, "photo"):
        types.add("image")

    return types


def needs_specific_assistance(message):

    text = smart_normalize(message)

    terms = (
        "price",
        "pricing",
        "cost",
        "quotation",
        "quote",
        "how much",
        "charges",
        "installation",
        "installation charges",
        "technical specifications",
        "technical specification",
        "technical details",
        "product details",
        "product information",
        "more information",
        "warranty",
        "guarantee",
        "repair",
        "not working",
        "complaint",
        "service",
        "refund",
        "problem",
        "contact your team",
        "speak with your team",
        "talk to your team",
        "price entha",
        "cost entha",
        "details kavali",
        "price kavali",
    )

    return any(
        contains_phrase(text, term)
        for term in terms
    )


def _match_configured_response(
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

    if any(re.search(pattern, normalized) for pattern in NEGATIVE_PATTERNS):

        return {
            "matched": False,
            "reason": "negative_request",
        }

    smart_text = smart_normalize(message)

    products = detect_product(message)

    requested_types = detect_requested_types(message)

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

    assistance_requested = needs_specific_assistance(message)

    candidates = []

    for rule in rules:

        if not include_inactive and not rule.get("active"):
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

        if requested_types and response_type not in requested_types:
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

            score = (1000 if exact else 500) + len(phrase.split()) * 20

            if best_match is None or score > best_match["score"]:

                best_match = {
                    "keyword": keyword,
                    "score": score,
                }

                # Intelligent product and media matching.
        # Exact and phrase rules remain unchanged.

        if match_type == "smart":

            if products and not requested_types:
                if assistance_requested:
                    continue

                if not assistance_requested:

                    # A product-only enquiry should use
                    # its explicitly configured default.

                    if not rule.get(
                        "default_product_response",
                        False,
                    ):
                        continue

                    if best_match is None:

                        best_match = {
                            "keyword": products[0].replace("_", " "),
                            "score": 400,
                        }

            elif requested_types:

                # Product category and response type
                # were already checked above.
                #
                # A complete trigger sentence is no
                # longer required for Smart rules.

                if best_match is None:

                    best_match = {
                        "keyword": (
                            products[0].replace("_", " ")
                            if products
                            else {
                                "document": "catalogue",
                                "video": "video",
                                "image": "photo",
                            }.get(response_type, "")
                        ),
                        "score": 300,
                    }

        if best_match:

            candidates.append(
                {
                    "rule": rule,
                    "keyword": best_match["keyword"],
                    "score": best_match["score"],
                    "priority": rule.get(
                        "priority",
                        100,
                    ),
                }
            )

    if not candidates:

        return {
            "matched": False,
            "reason": (
                "product_response_unavailable" if products else "no_matching_rule"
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

        if best["priority"] == second["priority"] and best["score"] == second["score"]:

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
        "product_category": rule["product_category"],
        "response_type": rule["response_type"],
        "media_asset_id": rule.get("media_asset_id"),
        "reply": rule.get("reply", ""),
        "contact_tag": rule.get("contact_tag"),
        "handoff": rule.get("handoff", False),
        "salesperson_id": rule.get("salesperson_id"),
    }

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

    # Preserve existing product response rules.

    regular_rules = [
        rule
        for rule in rules
        if rule.get("product_category") != "fallback"
    ]

    result = _match_configured_response(
        message,
        regular_rules,
        include_inactive=include_inactive,
    )

    products = detect_product(message)

    requested_types = detect_requested_types(message)

    assistance_requested = needs_specific_assistance(
        message
    )

    # A configured response has priority,
    # except inappropriate default media for
    # assistance enquiries without a media request.

    if result.get("matched"):

        if not (
            assistance_requested
            and not requested_types
            and result.get("response_type") != "text"
        ):

            return result

        result = {
            "matched": False,
            "reason": "assistance_requested",
        }

    fallback_rules = [
        rule
        for rule in rules
        if (
            rule.get("product_category") == "fallback"

            and rule.get("response_type") == "text"

            and (
                include_inactive
                or rule.get("active")
            )

            and (rule.get("reply") or "").strip()
        )
    ]

    if not fallback_rules:

        return result

    # Only one eligible fallback should exist.
    # Do not guess if several have been configured.

    if len(fallback_rules) != 1:

        return {
            "matched": False,
            "reason": "ambiguous_fallback",
        }

    rule = fallback_rules[0]

    smart_text = smart_normalize(message)

    matching_keywords = [
        keyword
        for keyword in rule.get("keywords", [])

        if contains_phrase(
            smart_text,
            smart_normalize(keyword),
        )
    ]

    # Do not send a fallback for every random message.

    if not (
        assistance_requested
        or matching_keywords
        or products
        or requested_types
    ):

        return result

    matched_keyword = (
        matching_keywords[0]
        if matching_keywords
        else products[0].replace("_", " ")
        if products
        else "assistance_requested"
        if assistance_requested
        else "requested_media_unavailable"
    )

    return {
        "matched": True,
        "reason": "fallback_matched",
        "rule_id": rule["id"],
        "rule_name": rule["name"],
        "matched_keyword": matched_keyword,
        "product_category": "fallback",
        "response_type": "text",
        "media_asset_id": None,
        "reply": rule["reply"],
        "contact_tag": rule.get("contact_tag"),
        "handoff": False,
        "salesperson_id": None,
    }