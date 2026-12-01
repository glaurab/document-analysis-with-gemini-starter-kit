"""Ready-made starting points for the wizard: natural-language briefs, fields and label sets.

Presets prefill Step 2 (Documents) in plain natural language and also provide
matching structured fallback definitions for offline use. Every value stays
editable in the wizard.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from . import catalog


def _field(name: str, type_: str, description: str, choices: Optional[List[str]] = None,
           only_if: str = "") -> Dict[str, Any]:
    return {
        "name": name,
        "type": type_,
        "description": description,
        "choices": list(choices or []),
        "only_if": only_if,
    }


def _label(name: str, description: str) -> Dict[str, str]:
    return {"name": name, "description": description}


OCR_PRESETS: Dict[str, Dict[str, Any]] = {
    "eu_forms": {
        "title": "Mixed printed & handwritten forms (EU)",
        "context": "European administrative and business forms mixing printed labels and cursive handwriting",
        "description": (
            "Transcribe every page completely into Markdown, keeping headings, tables and form "
            "fields clearly paired with their handwritten answers. Watch out for visually similar "
            "handwritten characters (such as 0/O, 1/l/I, 5/S, rn/m, u/v)."
        ),
        "notes": "Keep original languages without translating; mark unreadable text as [illegible].",
        "options": catalog.default_document_options("ocr"),
    },
    "scanned_docs": {
        "title": "Scanned multi-page reports",
        "context": "Scanned business reports, contracts and correspondence",
        "description": (
            "Transcribe full printed text, numbered clauses, headers, footers and tables into "
            "clean Markdown while preserving reading order and section hierarchy."
        ),
        "notes": "Ignore page stamps, watermarks and punch holes unless they obscure words.",
        "options": ["layout", "strict_accuracy", "keep_language", "ignore_artifacts"],
    },
}


EXTRACTION_PRESETS: Dict[str, Dict[str, Any]] = {
    "w4": {
        "title": "IRS Form W-4 (US)",
        "context": "IRS Form W-4 (Employee's Withholding Certificate), issued by the Internal Revenue Service (IRS)",
        "description": (
            "Extract the employee's personal, withholding, signature and employer details from IRS Form W-4:\n"
            "- Employee first name (and middle initial) and last name from Step 1(a)\n"
            "- Social Security number from Step 1(b), keeping digits and dashes verbatim\n"
            "- Street address and city/state/ZIP from Step 1(a)\n"
            "- Filing status checked in Step 1(c): single or married filing separately, "
            "married filing jointly or qualifying surviving spouse, or head of household\n"
            "- Whether the multiple jobs / spouse works checkbox in Step 2(c) is ticked\n"
            "- Dependents total amount on line 3 (Step 3) and extra withholding on line 4(c)\n"
            "- Whether a physical signature (handwritten or stamped) is present in Step 5, "
            "and the signature date ONLY if a signature is present\n"
            "- Employer name and address, first date of employment, and Employer Identification Number (EIN)"
        ),
        "notes": "Format dates as YYYY-MM-DD and return numeric amounts without currency symbols.",
        "options": catalog.default_document_options("extract"),
        "document_name": "IRS Form W-4 (Employee's Withholding Certificate)",
        "issuer": "Internal Revenue Service (IRS)",
        "fields": [
            _field("employee_first_name", "text",
                   "The employee's first name and middle initial, in Step 1(a)."),
            _field("employee_last_name", "text", "The employee's last name, in Step 1(a)."),
            _field("social_security_number", "text",
                   "The employee's Social Security number, in Step 1(b). "
                   "Keep the digits and dashes exactly as written."),
            _field("address", "text", "The street address, in Step 1(a)."),
            _field("city_state_zip", "text", "The city or town, state, and ZIP code, in Step 1(a)."),
            _field("filing_status", "choice", "The filing status box checked in Step 1(c).",
                   ["single_or_married_filing_separately",
                    "married_filing_jointly_or_qualifying_surviving_spouse",
                    "head_of_household"]),
            _field("multiple_jobs_or_spouse_works", "checkbox",
                   "True if the box in Step 2(c) is checked."),
            _field("dependents_total_amount", "number",
                   "The total amount entered on line 3, in Step 3 (Claim Dependent and Other Credits)."),
            _field("extra_withholding", "number",
                   "The extra withholding per pay period entered on line 4(c)."),
            _field("signature_present", "checkbox",
                   "True if the employee's signature is physically present in Step 5 "
                   "(handwritten or stamped)."),
            _field("signature_date", "date",
                   "The date written next to the employee's signature, in Step 5.",
                   only_if="signature_present"),
            _field("employer_name_and_address", "text",
                   "The employer's name and address, in the Employers Only section."),
            _field("first_date_of_employment", "date",
                   "The first date of employment, in the Employers Only section."),
            _field("employer_identification_number", "text",
                   "The Employer Identification Number (EIN), in the Employers Only section."),
        ],
    },
    "eu_invoice": {
        "title": "Invoice (EU)",
        "context": "European supplier invoice",
        "description": (
            "Extract the key header, tax and payment fields from a supplier invoice:\n"
            "- Supplier legal name and VAT identification number (including country prefix such as FR, DE or IT)\n"
            "- Customer name\n"
            "- Unique invoice number, issue date and payment due date\n"
            "- Currency (EUR, GBP, CHF, USD, or other)\n"
            "- Total excluding VAT, total VAT amount, and total including VAT\n"
            "- Whether VAT reverse charge applies (checkbox)\n"
            "- Supplier IBAN for payment, if printed on the invoice"
        ),
        "notes": "Format dates as YYYY-MM-DD and return amounts as plain numbers without currency symbols.",
        "options": catalog.default_document_options("extract"),
        "document_name": "Supplier invoice",
        "issuer": "",
        "fields": [
            _field("supplier_name", "text", "The legal name of the company that issued the invoice."),
            _field("supplier_vat_number", "text",
                   "The supplier's VAT identification number, including the country prefix "
                   "(for example FR, DE or IT)."),
            _field("customer_name", "text",
                   "The name of the company or person the invoice is addressed to."),
            _field("invoice_number", "text", "The unique invoice number."),
            _field("invoice_date", "date", "The date the invoice was issued."),
            _field("due_date", "date", "The payment due date."),
            _field("currency", "choice", "The currency of the invoice amounts.",
                   ["EUR", "GBP", "CHF", "USD", "other"]),
            _field("total_excluding_vat", "number", "The total amount before VAT."),
            _field("vat_amount", "number", "The total VAT amount."),
            _field("total_including_vat", "number", "The total amount payable, VAT included."),
            _field("reverse_charge", "checkbox",
                   "True if the invoice states that the VAT reverse charge applies."),
            _field("iban", "text", "The supplier's IBAN for payment, if printed on the invoice."),
        ],
    },
}

LABEL_PRESETS: Dict[str, Dict[str, Any]] = {
    "us_tax": {
        "title": "US tax and payroll",
        "context": "US tax and payroll documents",
        "description": (
            "- FormW4: Employee's Withholding Certificate (IRS Form W-4), with personal info, "
            "filing status checkboxes, dependent adjustments and employee signature.\n"
            "- FormW2: Wage and Tax Statement (IRS Form W-2), employer year-end summary of annual "
            "wages and federal, state, Social Security and Medicare taxes in numbered boxes.\n"
            "- Form1040: U.S. Individual Income Tax Return (IRS Form 1040), multi-page annual return "
            "with numbered lines for income, tax, refund or balance due, and bank details.\n"
            "- PayStub: Pay stub / earnings statement for one pay period showing gross pay, "
            "itemized deductions, net pay and year-to-date totals."
        ),
        "notes": "",
        "domain": "US tax and payroll documents",
        "items": [
            _label("FormW4",
                   "Employee's Withholding Certificate (IRS Form W-4). Completed by an employee "
                   "when starting a job. Contains personal information, filing status checkboxes, "
                   "adjustments for dependents and other income, and the employee's signature."),
            _label("FormW2",
                   "Wage and Tax Statement (IRS Form W-2). Issued by an employer after the end of "
                   "the year. Shows annual wages and the federal, state, Social Security and "
                   "Medicare taxes withheld, in numbered boxes."),
            _label("Form1040",
                   "U.S. Individual Income Tax Return (IRS Form 1040). Annual return filed by an "
                   "individual. Usually spans several pages with numbered lines for income, tax, "
                   "payments, the refund or amount owed, and bank details for direct deposit."),
            _label("PayStub",
                   "Pay stub (earnings statement). Issued by an employer for one pay period. Shows "
                   "gross pay, itemized deductions, net pay and year-to-date totals, usually with "
                   "the employer name and the pay period dates."),
        ],
    },
    "uk_payroll": {
        "title": "UK payroll and tax",
        "context": "UK payroll and tax documents",
        "description": (
            "- P45: Details of employee leaving work, showing tax code, leaving date, and total pay "
            "and tax to date in the tax year.\n"
            "- P60: End of Year Certificate issued after 5 April summarizing annual pay, Income Tax "
            "and National Insurance contributions.\n"
            "- SA100: HMRC Self Assessment tax return spanning several pages with numbered boxes "
            "for income, reliefs and personal details.\n"
            "- Payslip: Single pay period statement showing gross pay, Income Tax, National Insurance "
            "and net pay."
        ),
        "notes": "",
        "domain": "UK payroll and tax documents",
        "items": [
            _label("P45",
                   "Details of employee leaving work (form P45). Given by an employer when an "
                   "employee leaves. Shows the tax code, the leaving date, and total pay and tax "
                   "to date in the tax year."),
            _label("P60",
                   "End of Year Certificate (form P60). Given by an employer after the tax year "
                   "ends on 5 April. Summarizes total pay, Income Tax and National Insurance "
                   "contributions for the year."),
            _label("SA100",
                   "Self Assessment tax return (form SA100). Annual return filed by an individual "
                   "with HM Revenue and Customs. Spans several pages with numbered boxes for "
                   "income, reliefs and personal details."),
            _label("Payslip",
                   "Payslip. Issued by an employer for one pay period. Shows gross pay, deductions "
                   "such as Income Tax and National Insurance, and net pay."),
        ],
    },
    "business": {
        "title": "General business",
        "context": "general business documents",
        "description": (
            "- Invoice: Payment request from a supplier listing goods/services, amounts, taxes, "
            "total due and payment details.\n"
            "- PurchaseOrder: Buyer order to a supplier with order number, quantities, agreed prices "
            "and delivery details.\n"
            "- Receipt: Proof of payment from a seller showing items bought, amount paid, payment "
            "method and date.\n"
            "- Contract: Multi-clause agreement between parties ending with signatures."
        ),
        "notes": "",
        "domain": "general business documents",
        "items": [
            _label("Invoice",
                   "Request for payment issued by a supplier. Lists goods or services, amounts, "
                   "taxes, a total due and payment details."),
            _label("PurchaseOrder",
                   "Order issued by a buyer to a supplier. Lists the items ordered, quantities, "
                   "agreed prices and delivery details, with an order number."),
            _label("Receipt",
                   "Proof of payment issued by a seller. Shows the items bought, the amount paid, "
                   "the payment method and the date."),
            _label("Contract",
                   "Agreement between two or more parties. Mostly continuous text organized in "
                   "numbered clauses, ending with signatures."),
        ],
    },
}

DEFAULT_OCR_PRESET = "eu_forms"
DEFAULT_EXTRACTION_PRESET = "w4"
DEFAULT_LABEL_PRESET = "us_tax"


def presets_for_task(task: str) -> Dict[str, Dict[str, Any]]:
    if task == "ocr":
        return OCR_PRESETS
    if task == "extract":
        return EXTRACTION_PRESETS
    if task in catalog.LABEL_TASKS:
        return LABEL_PRESETS
    return {}


def default_preset_key(task: str) -> Optional[str]:
    if task == "ocr":
        return DEFAULT_OCR_PRESET
    if task == "extract":
        return DEFAULT_EXTRACTION_PRESET
    if task in catalog.LABEL_TASKS:
        return DEFAULT_LABEL_PRESET
    return None


def documents_preset(task: str, key: str) -> Dict[str, Any]:
    """Natural-language Step 2 preset dict for the given task and key."""
    preset = presets_for_task(task)[key]
    return {
        "context": preset.get("context", ""),
        "description": preset.get("description", ""),
        "options": list(preset.get("options") or catalog.default_document_options(task)),
        "notes": preset.get("notes", ""),
    }


def extraction_preset(key: str) -> Dict[str, Any]:
    """Returns a deep copy, so callers can edit the result freely."""
    preset = EXTRACTION_PRESETS[key]
    return {
        "document_name": preset["document_name"],
        "issuer": preset["issuer"],
        "fields": [dict(f, choices=list(f["choices"])) for f in preset["fields"]],
    }


def label_preset(key: str) -> Dict[str, Any]:
    """Returns a deep copy, so callers can edit the result freely."""
    preset = LABEL_PRESETS[key]
    return {"domain": preset["domain"], "items": [dict(item) for item in preset["items"]]}
