"""Fallback 13F XML parser for when edgartools fails or for raw XML files."""

import xml.etree.ElementTree as ET
from pathlib import Path
import pandas as pd
import os
from config import PARQUET_STAGING_DIR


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


def parse_all(xml_paths: list) -> list[str]:
    """Parse multiple XML files and return list of parquet paths."""
    all_records = []
    for xml_path in xml_paths:
        records = parse_13f_xml_file(xml_path)
        all_records.extend(records)
    
    if all_records:
        quarter = _infer_quarter_from_path(xml_paths[0])
        parquet_path = save_holdings_to_parquet(all_records, quarter)
        return [parquet_path]
    return []


def save_holdings_to_parquet(records: list[dict], quarter: str) -> str:
    """
    Save parsed holdings records to a Parquet file.
    Returns the path to the written file.
    """
    df = pd.DataFrame(records)
    df["shares"]       = pd.to_numeric(df["shares"], errors="coerce").fillna(0).astype(int)
    df["value"]        = pd.to_numeric(df["value_thousands"], errors="coerce").fillna(0).astype(int)
    df["ticker"]       = df.get("ticker", pd.Series([""] * len(df))).fillna("")
    df["company_name"] = df.get("name_of_issuer", pd.Series([""] * len(df))).fillna("")
    df["quarter"]      = quarter

    # Rename columns to match schema
    df = df.rename(columns={
        "cusip": "cusip",
        "name_of_issuer": "company_name"
    })
    
    # Select only required columns
    output_df = pd.DataFrame({
        "cusip": df["cusip"],
        "ticker": df["ticker"],
        "company_name": df["company_name"],
        "shares": df["shares"],
        "value": df["value"],
        "quarter": df["quarter"]
    })

    out_path = os.path.join(PARQUET_STAGING_DIR, f"holdings_{quarter}.parquet")
    output_df.to_parquet(out_path, index=False)
    print(f"[Parser] Wrote {len(output_df)} rows to {out_path}")
    return out_path


def _infer_quarter_from_path(xml_path: str) -> str:
    """Infer quarter string from XML path."""
    import re
    # Try to extract year and quarter from path
    match = re.search(r'(\d{4})[_-]?Q?(\d)', xml_path)
    if match:
        year = match.group(1)[-2:]  # Last 2 digits
        quarter = match.group(2)
        return f"{quarter}Q{year}"
    return "4Q25"  # Default fallback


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
