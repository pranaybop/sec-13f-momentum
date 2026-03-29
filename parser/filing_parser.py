"""Fallback 13F XML parser for when edgartools fails or for raw XML files."""

import xml.etree.ElementTree as ET
from pathlib import Path


# SEC 13F XML namespaces
NS = {
    "13f": "http://www.sec.gov/edgar/document/thirteenf/informationtable",
}


def parse_13f_xml(xml_content: str) -> list[dict]:
    """Parse a 13F information table XML string into a list of holding dicts.

    This is the fallback parser for when edgartools can't parse a filing.
    """
    root = ET.fromstring(xml_content)

    holdings = []
    for entry in root.findall(".//13f:infoTable", NS):
        holding = {
            "name_of_issuer": _text(entry, "13f:nameOfIssuer"),
            "title_of_class": _text(entry, "13f:titleOfClass"),
            "cusip": _text(entry, "13f:cusip"),
            "value_thousands": _int(entry, "13f:value"),
            "shares": _shares(entry),
            "shares_type": _shares_type(entry),
            "investment_discretion": _text(entry, "13f:investmentDiscretion"),
            "put_call": _text(entry, "13f:putCall"),
        }
        holdings.append(holding)

    # If namespace didn't match, try without namespace
    if not holdings:
        for entry in root.iter():
            if entry.tag.endswith("infoTable") and entry.tag != root.tag:
                holding = {
                    "name_of_issuer": _text_no_ns(entry, "nameOfIssuer"),
                    "title_of_class": _text_no_ns(entry, "titleOfClass"),
                    "cusip": _text_no_ns(entry, "cusip"),
                    "value_thousands": _int_no_ns(entry, "value"),
                    "shares": _shares_no_ns(entry),
                    "shares_type": _shares_type_no_ns(entry),
                    "investment_discretion": _text_no_ns(entry, "investmentDiscretion"),
                    "put_call": _text_no_ns(entry, "putCall"),
                }
                holdings.append(holding)

    return holdings


def parse_13f_xml_file(filepath: str | Path) -> list[dict]:
    """Parse a 13F XML file from disk."""
    content = Path(filepath).read_text()
    return parse_13f_xml(content)


def _text(parent, tag: str) -> str | None:
    el = parent.find(tag, NS)
    return el.text.strip() if el is not None and el.text else None


def _int(parent, tag: str) -> int | None:
    val = _text(parent, tag)
    return int(val) if val else None


def _shares(parent) -> int | None:
    amt = parent.find("13f:shrsOrPrnAmt", NS)
    if amt is not None:
        val = amt.find("13f:sshPrnamt", NS)
        return int(val.text.strip()) if val is not None and val.text else None
    return None


def _shares_type(parent) -> str | None:
    amt = parent.find("13f:shrsOrPrnAmt", NS)
    if amt is not None:
        val = amt.find("13f:sshPrnamtType", NS)
        return val.text.strip() if val is not None and val.text else None
    return None


# No-namespace variants for fallback parsing
def _text_no_ns(parent, local_name: str) -> str | None:
    for el in parent:
        if el.tag.endswith(local_name):
            return el.text.strip() if el.text else None
    return None


def _int_no_ns(parent, local_name: str) -> int | None:
    val = _text_no_ns(parent, local_name)
    return int(val) if val else None


def _shares_no_ns(parent) -> int | None:
    for el in parent:
        if el.tag.endswith("shrsOrPrnAmt"):
            for child in el:
                if child.tag.endswith("sshPrnamt"):
                    return int(child.text.strip()) if child.text else None
    return None


def _shares_type_no_ns(parent) -> str | None:
    for el in parent:
        if el.tag.endswith("shrsOrPrnAmt"):
            for child in el:
                if child.tag.endswith("sshPrnamtType"):
                    return child.text.strip() if child.text else None
    return None
