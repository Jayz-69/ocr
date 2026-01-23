frappe.ui.form.on("Invoice Ocr", {
    refresh(frm) {

        // --------------------------------------------------
        // CLEAR ACTIONS
        // --------------------------------------------------
        frm.clear_custom_buttons("Actions");

        // --------------------------------------------------
        // EXTRACT DATA BUTTON + TOAST
        // --------------------------------------------------
        if (
            !frm.is_new() &&
            frm.doc.upload_file &&
            !frm.doc.extracted_data &&
            !frm.doc.upload_file.toLowerCase().endsWith(".pdf")
        ) {
            frm.add_custom_button("Extract Data", () => {
                frappe.call({
                    method: "ocr.invoice_ocr_utils.extract_data",
                    args: { docname: frm.doc.name },
                    freeze: true,
                    freeze_message: "Extracting invoice...",
                    callback() {
                        frappe.show_alert({
                            message: "OCR Triggered",
                            indicator: "green"
                        });
                    }
                });
            });
        }

        // --------------------------------------------------
        // SUPPLIER CHECK → BUTTON IN ACTIONS
        // --------------------------------------------------
        if (frm.doc.vendor_name) {
            frappe.db.exists("Supplier", frm.doc.vendor_name)
                .then(exists => {
                    if (!exists) {
                        frm.set_df_property(
                            "vendor_name",
                            "description",
                            "<span style='color:red'>Supplier does not exist.</span>"
                        );

                        frm.add_custom_button(
                            `Create Supplier: ${frm.doc.vendor_name}`,
                            () => {
                                frappe.new_doc("Supplier", {
                                    supplier_name: frm.doc.vendor_name
                                });
                            },
                            "Actions"
                        );
                    } else {
                        frm.set_df_property("vendor_name", "description", "");
                    }
                });
        }

        // --------------------------------------------------
        // ITEMS CHECK
        // --------------------------------------------------
        handle_missing_items(frm);

        // --------------------------------------------------
        // CREATE PURCHASE INVOICE (TOP BUTTON)
        // --------------------------------------------------
        if (
            frm.doc.workflow_state === "Approved" &&
            !frm.doc.purchase_invoice
        ) {
            frm.add_custom_button("Create Purchase Invoice", () => {
                frappe.call({
                    method: "ocr.invoice_ocr_utils.create_purchase_invoice_from_ocr",
                    args: { docname: frm.doc.name },
                    freeze: true,
                    freeze_message: "Creating Purchase Invoice...",
                    callback(r) {
                        if (r.message) {
                            frappe.show_alert({
                                message: "Purchase Invoice created",
                                indicator: "green"
                            });
                            frm.reload_doc(); // hides button after creation
                        }
                    }
                });
            });
        }
    }
});


// ==================================================
// HANDLE MISSING ITEMS
// ==================================================
function handle_missing_items(frm) {

    frm.set_df_property("item_info", "hidden", 1);
    frm.fields_dict.item_info.$wrapper.empty();

    if (!frm.doc.item || !frm.doc.item.length) return;

    let missing_items = [];
    let checks = [];

    frm.doc.item.forEach(row => {
        if (!row.description) return;

        checks.push(
            frappe.db.exists("Item", row.description)
                .then(exists => {
                    if (!exists) missing_items.push(row.description);
                })
        );
    });

    Promise.all(checks).then(() => {
        if (!missing_items.length) return;

        frm.set_df_property("item_info", "hidden", 0);

        frm.fields_dict.item_info.$wrapper.html(
            "<span style='color:red'><b>Missing Items:</b></span><br><br>" +
            missing_items.map(item =>
                `• ${frappe.utils.escape_html(item)} does not exist`
            ).join("<br><br>")
        );

        missing_items.forEach(item_name => {
            frm.add_custom_button(
                `Create Item: ${item_name}`,
                () => {
                    frappe.new_doc("Item", {
                        item_code: item_name,
                        item_name: item_name,
                        stock_uom: "Nos",
                        is_stock_item: 0
                    });
                },
                "Actions"
            );
        });
    });
}
