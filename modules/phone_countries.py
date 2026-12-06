from collections import Counter

import phonenumbers
from phonenumbers import geocoder


def phone_of(storage, client, me) -> str | None:
    """An account's number: from get_me(), or as stored in its .jsession (not polled, or no answer)."""
    if me is not None and me.phone:
        return me.phone
    js = storage.jsessions_paths.get(storage.get_session_path(client))
    return str(js.account.account.phone_number) if js is not None else None


def country_of(phone) -> str | None:
    """The number's country as its ISO code — "RU", "KZ" (both +7), "US", "CA" (both +1) —; None if unknown, or a
    number of no country (Fragment's anonymous +888: "001")."""
    if not phone:
        return None
    try:
        code = phonenumbers.region_code_for_number(phonenumbers.parse(f"+{str(phone).lstrip('+')}", None))
    except Exception:
        return None
    return code if code and code.isalpha() and code != "ZZ" else None


def flag(code: str | None) -> str:
    """A country's ISO code as its flag: "RU" → 🇷🇺; "❔" for no country known."""
    if not code:
        return "❔"
    return "".join(chr(0x1F1E6 + ord(letter) - ord("A")) for letter in code.upper())


def name(code: str) -> str:
    """A country's name in Russian by its ISO code ("RU" → "Россия"); the code itself if phonenumbers has none."""
    example = phonenumbers.example_number(code.upper())
    return (geocoder.country_name_for_number(example, "ru") if example else "") or code.upper()


def label(code: str | None) -> str:
    """"🇷🇺 Россия"; "❔" for no country known."""
    return f"{flag(code)} {name(code)}" if code else "❔"


def summary(phones) -> str:
    """The accounts' countries, the most first: "🇷🇺 +7 Россия — 3 · 🇺🇸 +1 Соединенные Штаты — 2"; a row per
    country, not per code (+1: the USA and Canada, +7: Russia and Kazakhstan); "" with no number known."""
    countries: Counter = Counter()
    for phone in phones:
        if phone is None:
            continue
        try:
            parsed = phonenumbers.parse(f"+{phone.lstrip('+')}", None)
        except Exception:
            continue
        # the country, not description_for_number's region (a US number's is its city)
        country = country_of(phone)
        countries[parsed.country_code, geocoder.country_name_for_number(parsed, "ru") or "—",
                  flag(country)] += 1
    rows = sorted(countries.items(), key=lambda row: (-row[1], row[0]))
    return " · ".join(f"{flag_} +{code} {name} — {count}" for (code, name, flag_), count in rows)
