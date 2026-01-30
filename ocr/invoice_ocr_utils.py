import frappe
import requests
import json
import base64
import os
import tempfile
import re
from datetime import datetime
from frappe.utils.file_manager import get_file
from frappe.utils.background_jobs import enqueue
from frappe.utils.file_manager import get_file
from pdf2image import convert_from_bytes
import io


QWEN_URL = "http://192.168.26.97:11434/api/generate"



def handle_pdf_on_insert(doc, method=None):
    if not doc.upload_file:
        return

    if not doc.upload_file.lower().endswith(".pdf"):
        return

    # -----------------------------
    # Get PDF bytes
    # -----------------------------
    file_doc = get_file(doc.upload_file)
    pdf_bytes = file_doc[1]

    # -----------------------------
    # Convert PDF → images
    # -----------------------------
    pages = convert_from_bytes(pdf_bytes)

    created_docs = []

    for i, page in enumerate(pages):
        img_buffer = io.BytesIO()
        page.save(img_buffer, format="PNG")
        img_buffer.seek(0)

        # Save image as file in frappe
        file_name = f"{doc.name}_page_{i+1}.png"

        new_file = frappe.get_doc({
            "doctype": "File",
            "file_name": file_name,
            "is_private": 1,
            "content": img_buffer.read()
        }).insert(ignore_permissions=True)

        # -----------------------------
        # Create new Invoice OCR doc
        # -----------------------------
        new_doc = frappe.new_doc("Invoice Ocr")
        new_doc.upload_file = new_file.file_url
        new_doc.insert(ignore_permissions=True)

        created_docs.append(new_doc.name)

    frappe.db.commit()

    frappe.msgprint(
        f"PDF contained {len(created_docs)} pages. "
        f"Created {len(created_docs)} Invoice OCR records."
    )

# =========================================================
# JSON RECOVERY HELPER  ✅ ADDED
# =========================================================

def extract_first_json(text):
    """
    Extract the first JSON object from model output.
    Used when model adds explanations around JSON.
    """
    if not text:
        return None

    match = re.search(r"\{[\s\S]*\}", text)
    if match:
        return match.group(0)

    return None


def normalize_date(date_str):
    """
    Convert any OCR date format to YYYY-MM-DD for MariaDB/Frappe
    """
    if not date_str:
        return None

    formats = [
        "%d.%m.%Y",      # 28.10.2019
        "%d-%m-%Y",      # 17-02-2021
        "%d-%b-%Y",      # 21-Oct-2023
        "%d/%m/%Y",      # 21/10/2023
        "%Y-%m-%d",      # already correct
    ]

    for fmt in formats:
        try:
            return datetime.strptime(date_str, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue

    return None



# =========================================================
# PUBLIC ENTRY
# =========================================================

@frappe.whitelist()
def extract_data(docname):
    frappe.log_error(docname, "OCR DEBUG - Extract Triggered")

    enqueue(
        "ocr.invoice_ocr_utils.run_ocr_job",
        docname=docname,
        queue="long"
    )

    return "OK"


# =========================================================
# BACKGROUND JOB
# =========================================================

def run_ocr_job(docname):
    frappe.log_error(docname, "OCR DEBUG - Job Started")

    doc = frappe.get_doc("Invoice Ocr", docname)

    if not doc.upload_file:
        frappe.throw("Please upload an invoice image.")

    # ---------- Resolve file ----------
    file_doc = get_file(doc.upload_file)
    file_path = file_doc[1]

    if isinstance(file_path, bytes):
        ext = os.path.splitext(doc.upload_file)[1] or ".jpg"
        with tempfile.NamedTemporaryFile(delete=False, suffix=ext) as tmp:
            tmp.write(file_path)
            file_path = tmp.name

    frappe.log_error(file_path, "OCR DEBUG - File Path Resolved")

    # ---------- OCR ----------
    try:
        data = call_qwen_vision(file_path)
    except Exception as e:
        frappe.log_error(
            message=str(e),
            title="OCR DEBUG - OCR FAILED"
        )
        return

    frappe.log_error(
        json.dumps(data, indent=2),
        "OCR DEBUG - OCR JSON Parsed"
    )

    # ---------- Apply ----------
    apply_extracted_data(doc, data)

    frappe.log_error("Applying data completed", "OCR DEBUG - Apply Done")

    doc.flags.ignore_links = True
    doc.flags.ignore_mandatory = True
    doc.save(ignore_permissions=True)
    frappe.db.commit()

    frappe.log_error("Document saved successfully", "OCR DEBUG - Save Success")

    frappe.publish_realtime(
        event="invoice_ocr_done",
        message=doc.name,
        user=doc.owner
    )

# =========================================================
# OCR CALL  (JSON SAFE)
# =========================================================

def call_qwen_vision(img_path):
    frappe.log_error(img_path, "OCR DEBUG - Sending Image to Model")

    with open(img_path, "rb") as f:
        img_bytes = f.read()

    b64_image = base64.b64encode(img_bytes).decode("utf-8")

    payload = {
        "model": "qwen3-vl",
        "stream": False,
        "prompt": """
        Return ONLY valid JSON.
        No explanation. No markdown. No text.

        Use EXACT keys below.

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

        If missing, use "" or 0.
        JSON only.
        """,
        "images": [b64_image]
    }

    frappe.log_error(payload["prompt"], "OCR DEBUG - Prompt Sent")


    try:
        response = requests.post(QWEN_URL, json=payload)
        raw = response.json()
    except Exception as e:
        frappe.log_error(
            message=str(e),
            title="OCR DEBUG - HTTP ERROR"
        )
        frappe.throw("OCR HTTP error. Check OCR server connectivity.")

    # ---------- Log raw response (trimmed) ----------
    raw_preview = json.dumps(raw, indent=2)
    if len(raw_preview) > 4000:
        raw_preview = raw_preview[:4000] + "\n...TRUNCATED..."

    frappe.log_error(raw_preview, "OCR DEBUG - Raw Model Response")

    text = (raw.get("response") or "").strip()

    frappe.log_error(text[:4000], "OCR DEBUG - Raw Text Output")

    # =====================================================
    # JSON VALIDATION + RECOVERY  ✅ CORE FIX
    # =====================================================

    # 1️⃣ Try direct JSON parse
    try:
        parsed = json.loads(text)
        return parsed
    except Exception:
        pass

    # 2️⃣ Try extracting JSON block
    json_text = extract_first_json(text)

    if not json_text:
        frappe.throw("OCR failed: No JSON found in model output.")

    try:
        parsed = json.loads(json_text)
    except Exception as e:
        frappe.throw(f"OCR JSON parse failed after recovery: {str(e)}")

    return parsed


# =========================================================
# APPLY DATA
# =========================================================

def apply_extracted_data(doc, data):
    frappe.log_error("Applying extracted fields", "OCR DEBUG - Apply Start")

    doc.extracted_data = json.dumps(data, indent=2)

    doc.vendor_name = data.get("vendor_name", "")
    doc.invoice_no = data.get("invoice_no", "")
    doc.invoice_date = data.get("invoice_date", "")
    doc.total_amount = data.get("total_amount", 0)
    doc.purchase_order = data.get("purchase_order", "")
    doc.purchase_reciept = data.get("purchase_receipt", "")

    doc.set("item", [])

    for row in data.get("items", []):
        doc.append("item", {
            "description": row.get("description", ""),
            "quantity": row.get("quantity", 0),
            "unit_price": row.get("unit_price", 0),
            "total_price": row.get("total_price", 0)
        })

    frappe.log_error(
        f"{len(data.get('items', []))} item rows added",
        "OCR DEBUG - Items Applied"
    )

# =========================================================
# CREATE PURCHASE INVOICE (CALLED FROM JS)
# =========================================================

@frappe.whitelist()
def create_purchase_invoice_from_ocr(docname):
    doc = frappe.get_doc("Invoice Ocr", docname)

    # If already created, stop
    if doc.purchase_invoice:
        frappe.throw(f"Purchase Invoice {doc.purchase_invoice} already created.")

    pi = frappe.new_doc("Purchase Invoice")
    pi.supplier = doc.vendor_name
    pi.bill_no = doc.invoice_no
    pi.bill_date = frappe.utils.getdate(doc.invoice_date)
    pi.set_posting_time = 1

    for row in doc.item:
        pi.append("items", {
            "item_code": row.description,
            "qty": row.quantity or 1,
            "rate": row.unit_price or 0,
            "state": row.state,
            "purchase_order": doc.purchase_order,
            "purchase_receipt": doc.purchase_receipt
        })

    pi.insert(ignore_permissions=True)

    # 🔥 THE IMPORTANT PART
    doc.purchase_invoice = pi.name
    doc.save(ignore_permissions=True)

    frappe.db.commit()

    return {
        "pi_name": pi.name,
        "message": f"Purchase Invoice {pi.name} created successfully."
    }
