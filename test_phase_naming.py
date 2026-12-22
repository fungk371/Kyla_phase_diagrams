"""Tests for the standard experiment naming (run from this folder: python -m pytest -q)."""
import phase_naming as naming


def test_standard_names_single_and_blend():
    assert naming.standard_name("SLS", "N3196") == "SLS x N3196"
    assert naming.standard_name("8/7/2 SLE3S/SLS/CAPB pH 5.5", "JR30M") == "8/7/2 SLE3S SLS CAPB x JR30M"
    assert naming.standard_name("13/2 SLS/CAPB pH 5.5", "Fenugreek 501") == "13/2 SLS CAPB x Fenugreek"


def test_aliases_are_standardised():
    assert naming.standard_name("SLESS", "KG30M") == "SLE3S x KG30M"
    assert naming.standard_name("DSCG", "JR30M") == "SCG x JR30M"
    assert naming.standard_name("Rham", "KG30M") == "Rhamnolipid x KG30M"


def test_description_holds_date_blend_polymer_ph_and_water():
    text = naming.describe(surfactant_label="8/7/2 SLE3S/SLS/CAPB pH 5.5", polymer="JR30M", date="2026-11-18",
                           ph="5.5", hardness=7.0, reads=9, last_read_min=63.7)
    assert text == ("Run date: 2026-11-18 | Surfactant blend: 8 SLE3S 7 SLS 2 CAPB | Polymer: JR30M | pH 5.5 | "
                    "Water: 7 gpg | 9 reads to 63.7 min")
    undated = naming.describe(surfactant_label="SLS", polymer="AMT", date="2026-09-23", date_known=False)
    assert undated.startswith("Uploaded: 2026-09-23 (run date not recorded)") and "pH not recorded" in undated


def test_old_name_details_move_to_notes():
    text = naming.describe(surfactant_label="SLS", polymer="N3196", date="2026-09-29", old_name="N3196 x SLS pH 5.5 (active-corr x0.29 - RERUN)")
    assert "Notes: active-corr x0.29 - RERUN" in text and "Previous name: N3196 x SLS pH 5.5" in text
