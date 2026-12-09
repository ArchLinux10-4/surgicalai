"""Create and edit a real workbook the way a user would.

The file has several tabs, formulas (including a cross-sheet reference, a
named range, VLOOKUP, INDEX/MATCH, and XLOOKUP), currency and percent
formats, a frozen header, a filter, an Excel table, a chart, data
validation, conditional formatting, a comment, and a merged title. Pivot
tables are not created here: openpyxl 3.1.5 can read pivot XML, but it
cannot build a pivot table, and saving a workbook drops pivot caches. A second test changes values, extends the formulas, and
adds a tab. DataLab is checked only where it already reads or stores that
file: loading every tab, a SQL filter, a formula written by its writer, and
a byte-for-byte artifact round trip.
"""
from __future__ import annotations

import io
import sqlite3
from datetime import date

import pytest

from openpyxl import load_workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.comments import Comment
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.table import Table, TableStyleInfo


def _save(wb) -> bytes:
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _open(raw: bytes):
    return load_workbook(io.BytesIO(raw))


def _style_header(ws, columns: int) -> None:
    fill = PatternFill("solid", fgColor="1F4E79")
    font = Font(bold=True, color="FFFFFF")
    for col in range(1, columns + 1):
        cell = ws.cell(1, col)
        cell.fill = fill
        cell.font = font
        cell.alignment = Alignment(horizontal="center")


def _build_sales_workbook():
    from openpyxl import Workbook

    wb = Workbook()
    wb.properties.title = "March sales"
    wb.properties.creator = "SurgicalAI test"

    orders = wb.active
    orders.title = "Orders"
    orders.sheet_properties.tabColor = "1F4E79"
    orders.append(["Date", "Region", "Product", "Qty", "Price", "Line Total"])
    orders.append([date(2024, 3, 5), "West", "Widget", 10, 25, "=D2*E2"])
    orders.append([date(2024, 3, 6), "East", "Gadget", 4, 40, "=D3*E3"])
    orders.append([date(2024, 3, 7), "West", "Widget", 2, 25, "=D4*E4"])
    _style_header(orders, 6)
    for row in range(2, 5):
        orders.cell(row, 1).number_format = "YYYY-MM-DD"
        orders.cell(row, 4).number_format = "0"
        orders.cell(row, 5).number_format = '"$"#,##0.00'
        orders.cell(row, 6).number_format = '"$"#,##0.00'
    orders.column_dimensions["A"].width = 14
    orders.column_dimensions["C"].width = 18
    orders.freeze_panes = "A2"
    orders.auto_filter.ref = "A1:F4"
    orders["C2"].comment = Comment("Priority customer", "Sales")

    table = Table(displayName="OrdersTable", ref="A1:F4")
    table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True)
    orders.add_table(table)

    region = DataValidation(type="list", formula1='"West,East,North"', allow_blank=False)
    region.add("B2:B4")
    orders.add_data_validation(region)
    orders.conditional_formatting.add(
        "F2:F4",
        CellIsRule(
            operator="greaterThan",
            formula=["500"],
            fill=PatternFill("solid", fgColor="C6EFCE"),
        ),
    )

    rates = wb.create_sheet("Rates")
    rates.sheet_properties.tabColor = "548235"
    rates["A1"] = "Tax rate"
    rates["B1"] = 0.08
    rates["B1"].number_format = "0%"
    rates["A1"].font = Font(bold=True)
    wb.defined_names.add(DefinedName(name="TaxRate", attr_text="Rates!$B$1"))

    summary = wb.create_sheet("Summary")
    summary.sheet_properties.tabColor = "C65911"
    summary.merge_cells("A1:B1")
    summary["A1"] = "March summary"
    summary["A1"].font = Font(bold=True, size=16)
    summary["A3"] = "Subtotal"
    summary["B3"] = "=SUM(Orders!F2:F4)"
    summary["A4"] = "Average qty"
    summary["B4"] = "=AVERAGE(Orders!D2:D4)"
    summary["A5"] = "West orders"
    summary["B5"] = '=COUNTIF(Orders!B2:B4,"West")'
    summary["A6"] = "Tax"
    summary["B6"] = "=B3*TaxRate"
    summary["A7"] = "Band"
    summary["B7"] = '=IF(B3>500,"High","Low")'
    summary["B3"].number_format = '"$"#,##0.00'
    summary["B4"].number_format = "0.0"
    summary["B6"].number_format = '"$"#,##0.00'
    summary.column_dimensions["A"].width = 16

    chart = BarChart()
    chart.title = "Quantity"
    chart.y_axis.title = "Qty"
    data = Reference(orders, min_col=4, min_row=1, max_row=4)
    cats = Reference(orders, min_col=3, min_row=2, max_row=4)
    chart.add_data(data, titles_from_data=True)
    chart.set_categories(cats)
    summary.add_chart(chart, "D3")

    lookup = wb.create_sheet("Lookup")
    lookup.sheet_properties.tabColor = "2F5496"
    lookup.append(["Product", "List price"])
    lookup.append(["Widget", 25])
    lookup.append(["Gadget", 40])
    lookup.append(["Cable", 15])
    _style_header(lookup, 2)
    for row in range(2, 5):
        lookup.cell(row, 2).number_format = '"$"#,##0.00'
    lookup.column_dimensions["A"].width = 14
    lookup.freeze_panes = "A2"
    lookup.auto_filter.ref = "A1:B4"
    wb.defined_names.add(DefinedName(name="Catalog", attr_text="Lookup!$A$2:$B$4"))

    orders["G1"] = "Catalog price"
    orders["H1"] = "Matched price"
    orders["I1"] = "XLOOKUP price"
    for row in range(2, 5):
        product = f"C{row}"
        orders.cell(row, 7).value = f"=VLOOKUP({product},Catalog,2,FALSE)"
        orders.cell(row, 8).value = (
            f"=INDEX(Lookup!$B$2:$B$4,MATCH({product},Lookup!$A$2:$A$4,0))"
        )
        orders.cell(row, 9).value = (
            f"=XLOOKUP({product},Lookup!$A$2:$A$4,Lookup!$B$2:$B$4)"
        )
        for col in (7, 8, 9):
            orders.cell(row, col).number_format = '"$"#,##0.00'
    return wb


def _edit_sales_workbook(raw: bytes) -> bytes:
    """Change a price and the tax rate, add an order, and add a Notes tab."""
    wb = _open(raw)
    orders = wb["Orders"]
    orders["E2"] = 30
    orders["E2"].number_format = '"$"#,##0.00'
    orders.append([date(2024, 3, 8), "North", "Cable", 6, 15, "=D5*E5"])
    orders["A5"].number_format = "YYYY-MM-DD"
    orders["D5"].number_format = "0"
    orders["E5"].number_format = '"$"#,##0.00'
    orders["F5"].number_format = '"$"#,##0.00'
    orders["G5"] = "=VLOOKUP(C5,Catalog,2,FALSE)"
    orders["H5"] = "=INDEX(Lookup!$B$2:$B$4,MATCH(C5,Lookup!$A$2:$A$4,0))"
    orders["I5"] = "=XLOOKUP(C5,Lookup!$A$2:$A$4,Lookup!$B$2:$B$4)"
    for col in ("G", "H", "I"):
        orders[f"{col}5"].number_format = '"$"#,##0.00'
    orders.tables["OrdersTable"].ref = "A1:F5"
    orders.auto_filter.ref = "A1:F5"
    orders.data_validations.dataValidation[0].sqref = "B2:B5"

    summary = wb["Summary"]
    summary["B3"] = "=SUM(Orders!F2:F5)"
    summary["B4"] = "=AVERAGE(Orders!D2:D5)"
    summary["B5"] = '=COUNTIF(Orders!B2:B5,"West")'
    summary["B3"].number_format = '"$"#,##0.00'
    summary["B4"].number_format = "0.0"

    wb["Rates"]["B1"] = 0.10
    wb["Rates"]["B1"].number_format = "0%"

    notes = wb.create_sheet("Notes")
    notes.sheet_properties.tabColor = "7030A0"
    notes["A1"] = "March close"
    notes["A1"].font = Font(bold=True)
    notes["A2"] = "Price list"
    notes["A2"].hyperlink = "https://example.com/price-list"
    notes.column_dimensions["A"].width = 28
    return _save(wb)


def test_create_workbook_has_tabs_formulas_and_common_features():
    wb = _open(_save(_build_sales_workbook()))

    assert wb.sheetnames == ["Orders", "Rates", "Summary", "Lookup"]
    assert wb.properties.title == "March sales"
    orders = wb["Orders"]
    assert orders["A2"].value.date() == date(2024, 3, 5)
    assert orders["A2"].number_format == "YYYY-MM-DD"
    assert orders["B2"].value == "West"
    assert orders["D2"].value == 10
    assert orders["E2"].value == 25
    assert orders["E2"].number_format == '"$"#,##0.00'
    assert orders["F2"].value == "=D2*E2"
    assert orders["F3"].value == "=D3*E3"
    assert orders["F4"].value == "=D4*E4"
    assert orders["G2"].value == "=VLOOKUP(C2,Catalog,2,FALSE)"
    assert orders["H2"].value == "=INDEX(Lookup!$B$2:$B$4,MATCH(C2,Lookup!$A$2:$A$4,0))"
    assert orders["I2"].value == "=XLOOKUP(C2,Lookup!$A$2:$A$4,Lookup!$B$2:$B$4)"
    assert orders["G4"].value == "=VLOOKUP(C4,Catalog,2,FALSE)"
    assert orders.freeze_panes == "A2"
    assert orders.auto_filter.ref == "A1:F4"
    assert orders["A1"].font.bold is True
    assert orders.column_dimensions["C"].width == 18
    assert orders.sheet_properties.tabColor.rgb == "001F4E79"
    assert "OrdersTable" in orders.tables
    assert orders.tables["OrdersTable"].ref == "A1:F4"
    assert orders["C2"].comment.text == "Priority customer"
    assert len(orders.data_validations.dataValidation) == 1
    assert orders.data_validations.dataValidation[0].formula1 == '"West,East,North"'
    assert len(orders.conditional_formatting._cf_rules) == 1

    assert wb["Rates"]["B1"].value == 0.08
    assert wb["Rates"]["B1"].number_format == "0%"
    assert "TaxRate" in wb.defined_names
    assert wb.defined_names["TaxRate"].attr_text == "Rates!$B$1"
    assert wb.defined_names["Catalog"].attr_text == "Lookup!$A$2:$B$4"
    assert wb["Lookup"]["A2"].value == "Widget"
    assert wb["Lookup"]["B3"].value == 40
    assert wb["Lookup"]["B2"].number_format == '"$"#,##0.00'
    assert wb["Lookup"].freeze_panes == "A2"

    summary = wb["Summary"]
    assert summary["A1"].value == "March summary"
    assert "A1:B1" in [str(r) for r in summary.merged_cells.ranges]
    assert summary["B3"].value == "=SUM(Orders!F2:F4)"
    assert summary["B4"].value == "=AVERAGE(Orders!D2:D4)"
    assert summary["B5"].value == '=COUNTIF(Orders!B2:B4,"West")'
    assert summary["B6"].value == "=B3*TaxRate"
    assert summary["B7"].value == '=IF(B3>500,"High","Low")'
    assert summary["B3"].number_format == '"$"#,##0.00'
    assert len(summary._charts) == 1
    assert summary._charts[0].title.tx.rich.p[0].r[0].t == "Quantity"


def test_edit_updates_values_extends_formulas_and_adds_a_tab():
    edited = _edit_sales_workbook(_save(_build_sales_workbook()))
    wb = _open(edited)

    assert wb.sheetnames == ["Orders", "Rates", "Summary", "Lookup", "Notes"]
    orders = wb["Orders"]
    assert orders["E2"].value == 30
    assert orders["C5"].value == "Cable"
    assert orders["B5"].value == "North"
    assert orders["D5"].value == 6
    assert orders["F5"].value == "=D5*E5"
    assert orders["G5"].value == "=VLOOKUP(C5,Catalog,2,FALSE)"
    assert orders["H5"].value == "=INDEX(Lookup!$B$2:$B$4,MATCH(C5,Lookup!$A$2:$A$4,0))"
    assert orders["I5"].value == "=XLOOKUP(C5,Lookup!$A$2:$A$4,Lookup!$B$2:$B$4)"
    assert orders["G2"].value == "=VLOOKUP(C2,Catalog,2,FALSE)"
    assert orders["F2"].value == "=D2*E2"
    assert orders.tables["OrdersTable"].ref == "A1:F5"
    assert orders.auto_filter.ref == "A1:F5"
    assert str(orders.data_validations.dataValidation[0].sqref) == "B2:B5"
    assert orders["C2"].comment is not None
    assert len(orders.conditional_formatting._cf_rules) == 1

    assert wb["Rates"]["B1"].value == 0.10
    assert wb["Rates"]["B1"].number_format == "0%"
    assert wb.defined_names["TaxRate"].attr_text == "Rates!$B$1"
    assert wb.defined_names["Catalog"].attr_text == "Lookup!$A$2:$B$4"
    assert wb["Lookup"]["A4"].value == "Cable"

    summary = wb["Summary"]
    assert summary["B3"].value == "=SUM(Orders!F2:F5)"
    assert summary["B4"].value == "=AVERAGE(Orders!D2:D5)"
    assert summary["B5"].value == '=COUNTIF(Orders!B2:B5,"West")'
    assert summary["B6"].value == "=B3*TaxRate"
    assert len(summary._charts) == 1
    assert "A1:B1" in [str(r) for r in summary.merged_cells.ranges]

    notes = wb["Notes"]
    assert notes["A1"].value == "March close"
    assert notes["A2"].value == "Price list"
    assert notes["A2"].hyperlink.target == "https://example.com/price-list"
    assert notes.sheet_properties.tabColor.rgb == "007030A0"


def test_datalab_writer_stores_a_formula_cell():
    from services.datalab.writer import write_xlsx_bytes

    raw = write_xlsx_bytes(
        ["Item", "Qty", "Price", "Line Total"],
        [["Widget", "2", "10", "=B2*C2"]],
        sheet_name="Orders",
    )
    wb = _open(raw)
    assert wb.sheetnames == ["Orders"]
    assert wb["Orders"]["A2"].value == "Widget"
    assert wb["Orders"]["D2"].value == "=B2*C2"


def test_datalab_loader_reads_every_tab():
    from services.datalab.loader import load_workbook as load_data

    loaded = load_data(_save(_build_sales_workbook()), "march.xlsx")
    assert loaded.kind == "xlsx"
    assert [sheet.name for sheet in loaded.sheets] == [
        "Orders", "Rates", "Summary", "Lookup",
    ]
    orders = loaded.sheets[0]
    assert orders.columns == [
        "Date", "Region", "Product", "Qty", "Price", "Line Total",
        "Catalog price", "Matched price", "XLOOKUP price",
    ]
    assert orders.row_count == 3
    assert orders.rows[0][1] == "West"
    assert orders.rows[0][2] == "Widget"
    assert orders.rows[0][3] == "10"
    # Rates has no header row separate from its values, so the tax rate is a column name.
    assert loaded.sheets[1].columns == ["Tax rate", "0.08"]
    assert loaded.sheets[1].row_count == 0


def test_datalab_sql_filters_a_tab():
    from services.datalab.loader import load_workbook as load_data
    from services.datalab.sandbox import run_sql, table_names_for

    loaded = load_data(_save(_build_sales_workbook()), "march.xlsx")
    orders = next(sheet for sheet in loaded.sheets if sheet.name == "Orders")
    names = table_names_for([orders.name])
    tables = {names[orders.name]: (orders.columns, orders.rows)}
    ident = names[orders.name]
    columns, rows = run_sql(
        tables,
        f"SELECT product, qty FROM {ident} WHERE region = 'West' "
        "ORDER BY TRY_CAST(qty AS INTEGER)",
    )
    assert columns == ["product", "qty"]
    assert rows == [["Widget", "2"], ["Widget", "10"]]


@pytest.fixture()
def artifact_db(monkeypatch):
    import services.datalab.store as store

    uri = "file:exceluserworkbooks?mode=memory&cache=shared"
    keeper = sqlite3.connect(uri, uri=True, check_same_thread=False)

    def get_db():
        conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    store._schema_ready = False
    monkeypatch.setattr(store, "get_db", get_db)
    yield get_db
    keeper.close()


def test_artifact_store_roundtrips_the_edited_workbook(artifact_db):
    from services.datalab.store import get_artifact_bytes, save_artifact

    edited = _edit_sales_workbook(_save(_build_sales_workbook()))
    artifact_id = save_artifact(
        session_id="sess-excel",
        filename="march_v2.xlsx",
        raw=edited,
        origin="edited",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        file_id="file-excel",
    )
    restored = get_artifact_bytes(artifact_id)
    assert restored == edited
    wb = _open(restored)
    assert wb.sheetnames == ["Orders", "Rates", "Summary", "Lookup", "Notes"]
    assert wb["Orders"]["G5"].value == "=VLOOKUP(C5,Catalog,2,FALSE)"
    assert wb["Orders"]["F5"].value == "=D5*E5"
    assert wb["Summary"]["B6"].value == "=B3*TaxRate"
