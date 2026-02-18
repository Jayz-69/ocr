import frappe
import requests
import json
import base64
import os
import io
import re
from datetime import datetime
from pdf2image import convert_from_bytes
from frappe.utils.file_manager import get_file
from frappe.utils.background_jobs import enqueue

QWEN_URL = "http://192.168.22.75:11434/api/generate"


# =========================================================
# PDF HANDLER → BACKGROUND (no freeze)
# =========================================================

#Still inprogress
def handle_pdf_on_insert(doc, method=None):
    if not doc.upload_file or not doc.upload_file.lower().endswith(".pdf"):
        return

    enqueue(
        "ocr.invoice_ocr_utils.process_pdf_background",
        docname=doc.name,
        queue="long"
    )


def process_pdf_background(docname):
    doc = frappe.get_doc("Invoice Ocr", docname)

    file_doc = get_file(doc.upload_file)
    pdf_bytes = file_doc[1]
    pages = convert_from_bytes(pdf_bytes)

    for i, page in enumerate(pages):
        img_buffer = io.BytesIO()
        page.save(img_buffer, format="PNG")
        img_buffer.seek(0)

        new_file = frappe.get_doc({
            "doctype": "File",
            "file_name": f"{doc.name}_page_{i+1}.png",
            "is_private": 1,
            "content": img_buffer.read(),
            "attached_to_doctype": "Invoice Ocr",
            "attached_to_name": doc.name
        }).insert(ignore_permissions=True)

        if i == 0:
            doc.upload_file = new_file.file_url

    doc.save(ignore_permissions=True)
    frappe.db.commit()


# =========================================================
# JSON RECOVERY
# =========================================================
def extract_first_json(text):
    match = re.search(r"\{[\s\S]*\}", text)
    return match.group(0) if match else None


def normalize_date(date_str):
    formats = ["%d.%m.%Y", "%d-%m-%Y", "%d-%b-%Y", "%d/%m/%Y", "%Y-%m-%d"]
    for fmt in formats:
        try:
            return datetime.strptime(date_str, fmt).strftime("%Y-%m-%d")
        except:
            continue
    return None


# =========================================================
# WORKFLOW OCR ENTRY
# =========================================================
@frappe.whitelist()
def extract_data(docname):
    doc = frappe.get_doc("Invoice Ocr", docname)

    if doc.ocr_status != "Pending":
        frappe.log_error(doc.ocr_status, "OCR DEBUG - Skipped")
        return "Skipped"
    
    frappe.db.set_value("Invoice Ocr", docname, "ocr_status", "In-Progress")

    frappe.log_error(docname, "OCR DEBUG - Enqueue")

    enqueue(
        "ocr.invoice_ocr_utils.run_ocr_job",
        docname=docname,
        queue="long"
    )

    return "Started"




# =========================================================
# OCR BACKGROUND JOB
# =========================================================
def run_ocr_job(docname):
    frappe.log_error(docname, "OCR DEBUG - Job Started")

    try:
        doc = frappe.get_doc("Invoice Ocr", docname)
        frappe.log_error("Checking if doc is fetched",doc)
        frappe.log_error("Fetching file", "OCR DEBUG")

        file_doc = get_file(doc.upload_file)
        img_bytes = file_doc[1]

        frappe.log_error("Calling OCR model", "OCR DEBUG")

        data = call_qwen_vision(img_bytes)
        
        #After applying Regexp for clean JSON output
        frappe.log_error("After Extracting first JSON",data)


        #Get the latest doc 
        doc = frappe.get_doc("Invoice Ocr", docname)
        # Apply data to doc
        doc.vendor_name = data.get("vendor_name", "")
        doc.invoice_no = data.get("invoice_no", "")
        doc.invoice_date = normalize_date(data.get("invoice_date", ""))
        doc.total_amount = data.get("total_amount", 0)
        doc.ocr_status = "Completed"
        doc.set("item", [])
        for row in data.get("items", []):
            doc.append("item", {
                "description": row.get("description", ""),
                "quantity": row.get("quantity", 0),
                "unit_price": row.get("unit_price", 0),
                "total_price": row.get("total_price", 0)
            })
        
        doc.extracted_data = json.dumps(data, indent=2) 

        doc.flags.ignore_links = True
        doc.flags.ignore_mandatory = True
        doc.save(ignore_permissions=True)

        frappe.log_error("Applying data to document completed")

    except Exception as e:
        frappe.log_error(str(e), "OCR FAILED")

        frappe.db.set_value(
            "Invoice Ocr",
            docname,
            "ocr_status",
            "Failed"
        )
        



# =========================================================
# OCR CALL
# =========================================================
def call_qwen_vision(img_bytes):
    b64_image = base64.b64encode(img_bytes).decode("utf-8")

    payload = {
        "model": "qwen3-vl",
        "stream": False,
        "prompt": """
        Return ONLY valid JSON.

        {
        "vendor_name": "",
        "invoice_no": "",
        "invoice_date": "",
        "total_amount": 0,
        "items": [
            {
            "description": "",
            "quantity": 0,
            "unit_price": 0,
            "total_price": 0
            }
        ]
        }
        """,
        "images": [b64_image]
    }

    response = requests.post(QWEN_URL, json=payload).json()
    text = (response.get("response") or "").strip()
    frappe.log_error("Extracted response",text)
    json_text = extract_first_json(text)
    return json.loads(json_text)

    


# =========================================================
# RESET OCR STATUS (workflow)
# =========================================================
@frappe.whitelist()
def reset_ocr_status(docname):
    doc = frappe.get_doc("Invoice Ocr", docname)
    frappe.db.set_value("Invoice Ocr", docname,"ocr_status", "Pending")
    doc.flags.ignore_links = True
    doc.flags.ignore_mandatory = True
    


# =========================================================
# CREATE PURCHASE INVOICE
# =========================================================
@frappe.whitelist()
def create_purchase_invoice_from_ocr(docname):
    doc = frappe.get_doc("Invoice Ocr", docname)

    if doc.purchase_invoice:
        return

    pi = frappe.new_doc("Purchase Invoice")
    pi.supplier = doc.vendor_name
    pi.bill_no = doc.invoice_no
    pi.bill_date = frappe.utils.getdate(doc.invoice_date)

    for row in doc.item:
        pi.append("items", {
            "item_code": row.description,
            "qty": row.quantity or 1,
            "rate": row.unit_price or 0
        })

    pi.insert(ignore_permissions=True)

    doc.purchase_invoice = pi.name
    doc.save(ignore_permissions=True)
    frappe.db.commit()
