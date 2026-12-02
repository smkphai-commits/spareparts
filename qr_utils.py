import io
import qrcode


def document_payload(document_no):
    """Legacy document payload kept for backward compatibility."""
    doc = (document_no or "").strip()
    if not doc:
        raise ValueError("Document No. is required to generate a QR code.")
    return f"SMK-DOC:{doc}"


def parse_document_payload(value):
    value = (value or "").strip()
    prefix = "SMK-DOC:"
    if value.upper().startswith(prefix):
        doc = value[len(prefix):].strip()
        return doc or None
    return None


def machine_code_payload(machine_code):
    code = (machine_code or "").strip()
    if not code:
        raise ValueError("Machine Code is required to generate a QR code.")
    return f"SMK-MACHINE:{code}"


def parse_machine_code_payload(value):
    value = (value or "").strip()
    prefix = "SMK-MACHINE:"
    if value.upper().startswith(prefix):
        code = value[len(prefix):].strip()
        return code or None
    # Backward compatibility with older document-number QR labels.
    return parse_document_payload(value)


def machine_code_qr_png(machine_code, machine_name=""):
    payload = machine_code_payload(machine_code)
    qr = qrcode.QRCode(version=None, box_size=10, border=4)
    qr.add_data(payload)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#232C3D", back_color="white").convert("RGB")
    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def document_qr_png(document_no, machine_name=""):
    """Generate a clean, printable QR whose payload is based only on Document No."""
    payload = document_payload(document_no)
    qr = qrcode.QRCode(version=None, box_size=10, border=4)
    qr.add_data(payload)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#232C3D", back_color="white").convert("RGB")
    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()

# Backward-compatible aliases for any older imports.
machine_payload = document_payload
parse_machine_payload = parse_document_payload
machine_qr_png = machine_code_qr_png
