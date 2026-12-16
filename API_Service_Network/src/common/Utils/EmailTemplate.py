"""
Radian branded HTML email template — shared by every API_Service_Network module and blueprint.

    from common.Utils.EmailTemplate import email_wrap, status_pill

    html = email_wrap('Routing Card Error', 'Logged 12/15/2026 1:10 PM', status_pill('Error', ERROR_RED) + body)

- email_wrap(title, subtitle, body_html, eyebrow='INTUIFLOW') — black content card between the Radian header
  and footer images (pre-resized to 600px, inlined as base64 data URIs). `eyebrow` is the small grey label
  above the title (e.g. 'INTUIFLOW', 'ROUTING CARDS').
- status_pill(text, bg) — Outlook-safe rounded status pill (VML for Outlook Desktop, CSS elsewhere).

Images are loaded lazily on first use and cached, so importing this module never touches the disk.
"""

import base64
import io
import os
import threading

SUCCESS_GREEN = '#2ed40d'
ERROR_RED     = '#FE2003'
WARNING_AMBER = '#F59E0B'
ACCENT_YELLOW = '#FEC303'

_SOURCES = os.path.normpath(os.path.join(os.path.dirname(__file__), '..', 'Clients', 'Email', 'sources'))
_img_cache: dict[str, str] = {}
_img_lock = threading.Lock()


def _load_img(filename: str, target_width: int = 600) -> str:
    """Resize an image from common/Clients/Email/sources to target_width and return it as a data URI."""
    with _img_lock:
        if filename in _img_cache:
            return _img_cache[filename]
        from PIL import Image
        with Image.open(os.path.join(_SOURCES, filename)) as img:
            w, h = img.size
            if w != target_width:
                img = img.resize((target_width, round(h * target_width / w)), Image.LANCZOS)
            fmt  = 'JPEG' if filename.lower().endswith('.jpg') else 'PNG'
            mime = 'image/jpeg' if fmt == 'JPEG' else 'image/png'
            buf = io.BytesIO()
            img.save(buf, format=fmt)
        uri = f'data:{mime};base64,' + base64.b64encode(buf.getvalue()).decode()
        _img_cache[filename] = uri
        return uri


def status_pill(text: str, bg: str, color: str = '#ffffff') -> str:
    """Rounded status pill. Outlook Desktop gets a VML roundrect (the only true pill in the Word engine)."""
    font = "'Helvetica Neue',Helvetica,Arial,sans-serif"
    return (
        f'<!--[if mso]>'
        f'<table cellpadding="0" cellspacing="0" border="0" style="margin-bottom:20px;"><tr><td>'
        f'<v:roundrect xmlns:v="urn:schemas-microsoft-com:vml" xmlns:w="urn:schemas-microsoft-com:office:word" '
        f'arcsize="50%" fillcolor="{bg}" strokecolor="{bg}" style="height:32px;v-text-anchor:middle;width:140px;">'
        f'<w:anchorlock/>'
        f'<p style="margin:0;text-align:center;color:{color};font-family:{font};font-size:13px;font-weight:700;'
        f'mso-margin-top-alt:0;mso-margin-bottom-alt:0;">{text}</p>'
        f'</v:roundrect></td></tr></table>'
        f'<![endif]-->'
        f'<!--[if !mso]><!-->'
        f'<table cellpadding="0" cellspacing="0" border="0" style="margin-bottom:20px;mso-table-lspace:0pt;mso-table-rspace:0pt;">'
        f'<tr><td style="background:{bg};padding:5px 16px;border-radius:9999px;">'
        f'<span style="color:{color};font-weight:700;font-size:12px;font-family:{font};">{text}</span>'
        f'</td></tr></table>'
        f'<!--<![endif]-->'
    )


def email_wrap(title: str, subtitle: str, body_html: str, eyebrow: str = 'INTUIFLOW') -> str:
    """Wrap email content with the Radian branded header and footer."""
    header = _load_img('radian_header.png')
    footer = _load_img('radian_footer.jpg')
    return f"""
<!DOCTYPE html>
<html xmlns:v="urn:schemas-microsoft-com:vml" xmlns:o="urn:schemas-microsoft-com:office:office">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width,initial-scale=1.0">
  <!--[if mso]><xml><o:OfficeDocumentSettings><o:PixelsPerInch>96</o:PixelsPerInch><o:AllowPNG/></o:OfficeDocumentSettings></xml><![endif]-->
  <style>
    body {{ margin:0; padding:0; background-color:#ffffff; font-family:'Helvetica Neue',Helvetica,Arial,sans-serif; -webkit-text-size-adjust:100%; -ms-text-size-adjust:100%; }}
    table {{ border-collapse:collapse; mso-table-lspace:0pt; mso-table-rspace:0pt; }}
    img {{ border:0; display:block; -ms-interpolation-mode:bicubic; }}
  </style>
</head>
<body style="margin:0;padding:0;background-color:#ffffff;">
  <table width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="#ffffff">
    <tr><td align="center">
      <table width="600" cellpadding="0" cellspacing="0" border="0" style="width:600px;">

        <!-- Header image -->
        <tr><td style="line-height:0;font-size:0;padding:0;"><img src="{header}" alt="Radian" width="600" style="display:block;width:600px;border:0;"></td></tr>

        <!-- Content card -->
        <tr><td style="background-color:#000000;padding:14px 32px 16px 32px;">

          <p style="margin:0 0 4px 0;font-size:11px;font-weight:700;letter-spacing:2px;
                     text-transform:uppercase;color:#6b7280;">{eyebrow}</p>
          <h1 style="margin:0 0 16px 0;font-size:22px;font-weight:700;color:{ACCENT_YELLOW};">{title}</h1>

          <p style="margin:0 0 20px 0;font-size:13px;color:#9ca3af;">{subtitle}</p>

          {body_html}

          <p style="margin:24px 0 0 0;mso-margin-bottom-alt:0;font-size:11px;color:#6b7280;border-top:1px solid #374151;padding-top:16px;">
            This is an automated notification from Radian Internal Services.
          </p>

        </td></tr>

        <!-- Footer image -->
        <tr><td style="padding:0;line-height:0;font-size:0;"><img src="{footer}" alt="" width="600" style="display:block;width:600px;border:0;"></td></tr>

      </table>
    </td></tr>
  </table>
</body>
</html>"""
