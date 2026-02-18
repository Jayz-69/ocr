frappe.ui.form.on("Invoice Ocr", {

    before_workflow_action: async (frm) => {

        // -------------------------------
        // Extract Data
        // -------------------------------
        if (frm.selected_workflow_action === "Extract Data") {

            if (frm.doc.ocr_status !== "Pending") {
                frappe.msgprint("OCR already processed or in progress.");
                frappe.throw("Stop");
            }

            await frappe.call({
                method: "ocr.invoice_ocr_utils.extract_data",
                args: { docname: frm.doc.name }
            });

            frappe.show_alert("OCR started in background");
        }

        

        // -------------------------------
        // OCR Failed → Draft
        // -------------------------------
        if (frm.selected_workflow_action === "OCR Failed: Re-extraction Needed") {

            await frappe.call({
                method: "ocr.invoice_ocr_utils.reset_ocr_status",
                args: { docname: frm.doc.name }
            });

            frappe.show_alert("OCR status reset to Pending");
        }

        // -------------------------------
        // Create Purchase Invoice
        // -------------------------------
        if (frm.selected_workflow_action === "Create Purchase Invoice") {

            await frappe.call({
                method: "ocr.invoice_ocr_utils.create_purchase_invoice_from_ocr",
                args: { docname: frm.doc.name }
            });

            await frm.reload_doc();
            frappe.show_alert("Purchase Invoice created");
        }
    },

    refresh(frm) {
        handle_missing_items(frm);
    }
});


// --------------------------------------------------
// Missing items helper (unchanged)
// --------------------------------------------------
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
    });
}
