import asyncio
import base64
import copy
import json
import re
import python.common.helper as helper
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from zipfile import ZipFile
from io import BytesIO
from flask import Response
from jinja2 import Environment, FileSystemLoader, select_autoescape
from playwright.async_api import async_playwright
from python.common.enums import ErrorCode
from python.common.logging_utils import get_logger
from python.prohibition_web_svc.helpers import change_report_helper, mv6020_helper
from python.prohibition_web_svc.models.print_request_payload import PrintRequestPayload
from python.common.models.base import db

logger = get_logger(__name__)

EVENT_TYPE = 'Print - Document Render'

def set_event_type(**kwargs) -> tuple:
    """Set the event type for the print event."""
    logger.verbose('inside set_event_type()')
    kwargs['event_type'] = EVENT_TYPE
    return True, kwargs


def validate_print_payload(**kwargs) -> tuple:
    """Validate the print request payload using PrintRequestPayload model."""
    logger.verbose("inside validate_print_payload()")
    
    request = kwargs.get('request')
    if not request:
        kwargs['error'] = {
            'error_code': ErrorCode.P01,
            'error_details': "No request object found",
            'event_type': EVENT_TYPE,
            'func': validate_print_payload,
        }
        return False, kwargs

    try:
        # Get the JSON payload from the request
        if request.is_json:
            payload = request.get_json()
        else:
            payload = json.loads(request.data.decode('utf-8'))
        
        # Validate using PrintRequestPayload structure
        if not isinstance(payload, dict):
            raise ValueError("Payload must be a JSON object")
            
        # Validate required fields based on PrintRequestPayload model
        if 'template' not in payload or not payload['template']:
            logger.warning("validation error: missing or empty template")
            kwargs['error'] = {
                'error_code': ErrorCode.P01,
                'error_details': "Missing required field: template",
                'event_type': EVENT_TYPE,
                'func': validate_print_payload,
            }
            return False, kwargs
        
        if 'data' not in payload or not payload['data']:
            logger.warning("validation error: missing or empty data")
            kwargs['error'] = {
                'error_code': ErrorCode.P01,
                'error_details': "Missing required field: data",
                'event_type': EVENT_TYPE,
                'func': validate_print_payload,
            }
            return False, kwargs
        
        # Validate data field is a dictionary
        if not isinstance(payload['data'], dict):
            kwargs['error'] = {
                'error_code': ErrorCode.P01,
                'error_details': "Field 'data' must be an object",
                'event_type': EVENT_TYPE,
                'func': validate_print_payload,
            }
            return False, kwargs
        
        # Validate options if present
        if 'options' in payload and not isinstance(payload['options'], dict):
            kwargs['error'] = {
                'error_code': ErrorCode.P01,
                'error_details': "Field 'options' must be an object",
                'event_type': EVENT_TYPE,
                'func': validate_print_payload,
            }
            return False, kwargs
        
        validated_payload: PrintRequestPayload = payload
        kwargs['payload'] = validated_payload
        
        logger.verbose("payload validation successful")
        return True, kwargs
        
    except Exception as e:
        logger.error(e)
        kwargs['error'] = {
            'error_code': ErrorCode.P01,
            'error_details': f"Invalid JSON payload: {str(e)}",
            'event_type': EVENT_TYPE,
            'func': validate_print_payload,
        }
        return False, kwargs

_IMAGE_MIME_TYPES = {
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.gif': 'image/gif',
    '.svg': 'image/svg+xml',
}
MAX_CONCURRENT_RENDERS = 5


def _format_utc_date(value: str) -> str:
    parsed = datetime.fromisoformat(value.removesuffix('Z') + '+00:00' if value.endswith('Z') else value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).date().isoformat()


@lru_cache(maxsize=64)
def _image_data_url(image_path: str):
    """Return a base64 data URL for an image file, or None if it can't be read."""
    path = Path(image_path)
    if not path.exists():
        return None
    try:
        img_base64 = base64.b64encode(path.read_bytes()).decode('utf-8')
    except Exception as e:
        logger.warning(f"Could not load image {path}: {e}")
        return None
    mime_type = _IMAGE_MIME_TYPES.get(path.suffix.lower(), 'image/png')
    return f"data:{mime_type};base64,{img_base64}"


def _build_html(template_path: str, data: dict, output_type: str):
    """Render the Jinja template and inline relative images. Returns (html, template_data)."""
    template_dir = str(Path(template_path).parent) or "."
    template_name = Path(template_path).name

    env = Environment(
        loader=FileSystemLoader(template_dir),
        autoescape=select_autoescape(["html", "xml"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters['utc_date'] = _format_utc_date
    tpl = env.get_template(template_name)
    # Change report: police/ICBC copies get the highlights and deleted rows, other copies none.
    template_data = change_report_helper.context_for_copy({**data, 'output_type': output_type})
    html_str = tpl.render(data=template_data)

    def replace_image_src(match):
        src = match.group(1)
        if not src.startswith(('http://', 'https://', 'data:', 'file://')):
            data_url = _image_data_url(str(Path(template_dir) / src))
            if data_url:
                return f'src="{data_url}"'
        return match.group(0)

    return re.sub(r'src="([^"]*)"', replace_image_src, html_str), template_data


async def _render_page(browser, html_str: str, template_data: dict, output_type: str):
    """Render prepared HTML in its own browser context. Returns html str or pdf bytes."""
    context = await browser.new_context(
        viewport={"width": 816, "height": 1056},
        device_scale_factor=2  # High-DPI rendering helps thin lines survive
    )
    try:
        page = await context.new_page()
        await page.set_content(html_str, wait_until="networkidle")

        # Wait for auto-resize script to execute
        await page.evaluate("""
            () => {
                return new Promise((resolve) => {
                    if (document.readyState === 'complete') {
                        // Give extra time for auto-resize to complete
                        setTimeout(resolve, 100);
                    } else {
                        window.addEventListener('load', () => {
                            setTimeout(resolve, 100);
                        });
                    }
                });
            }
        """)

        if output_type.lower() == "html":
            return await page.content()

        form_details = template_data.get('form_details')
        header = {
            'form_no': form_details.get('form_no', ''),
            'form_title': form_details.get('form_title', ''),
            'subtext': form_details.get('subtext', '')
        }

        header_template = f"""
            <div style="display: flex; justify-content: space-between; width: 100%; padding: 10px 20px; font-family: Arial, sans-serif;">
                <span style="font-size: 11pt; font-weight: bold;">{header['form_title']}{' - ' + header['form_no'] if header['form_no'] else ''}</span>
                <span style="font-size: 9pt; font-weight: bold;">{header['subtext']}</span>
            </div>
        """

        # Footer includes form version, e.g. MV6020E (122025)
        footer = {
            'form_version': form_details.get('form_version', '')
        }

        footer_template = f"""
            <div style="display: flex; justify-content: space-between; width: 100%; padding: 5px 20px; font-family: Arial, sans-serif; font-size: 8pt;">
                <span>{footer['form_version']}</span>
                <span>Page <span class="pageNumber"></span> of <span class="totalPages"></span></span>
            </div>
        """

        return await page.pdf(
            width="8.5in",
            height="11in",
            print_background=True,
            display_header_footer=True,
            header_template=header_template,
            footer_template=footer_template,
            prefer_css_page_size=True,
        )
    finally:
        await context.close()


async def render_many_with_playwright_async(template_path: str, data_list: list, output_type: str = "pdf"):
    """Render several data sets with a single browser, concurrently.

    Returns a list of (success, content) tuples in the same order as data_list.
    """
    try:
        prepared = [_build_html(template_path, d, output_type) for d in data_list]
    except Exception as e:
        logger.error(e)
        return [(False, f"<h1>Error rendering template with Playwright</h1><p>{e}</p>")] * len(data_list)

    semaphore = asyncio.Semaphore(MAX_CONCURRENT_RENDERS)

    async def render_one(browser, html_str, template_data):
        async with semaphore:
            try:
                return True, await _render_page(browser, html_str, template_data, output_type)
            except Exception as e:
                logger.error(e)
                return False, f"<h1>Error rendering template with Playwright</h1><p>{e}</p>"

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True,
            args=["--disable-dev-shm-usage"]
        )
        try:
            return list(await asyncio.gather(
                *(render_one(browser, html_str, td) for html_str, td in prepared)
            ))
        finally:
            await browser.close()


async def render_with_playwright_async(template_path: str, data: dict, output_type: str = "pdf"):
    """Render the Jinja template using Playwright."""
    results = await render_many_with_playwright_async(template_path, [data], output_type)
    return results[0]

def add_change_report_context(**kwargs) -> tuple:
    """Highlight what a change report changed, in previews and downloads.

    The form reads the parent revision from Form.io and sends it as payload.parentData,
    as Camunda does for the emails. Built for every copy; the renderer keeps it on the
    police and ICBC copies only (change_report_helper.context_for_copy). Without the
    parent, those copies render with a banner saying the changes could not be
    highlighted. Never fails the print.
    """
    logger.verbose('inside add_change_report_context()')
    try:
        payload = kwargs.get('payload') or {}
        data = payload.get('data') or {}
        parent_data = payload.pop('parentData', None)
        if change_report_helper.is_change_report(data):
            data['change_report'] = change_report_helper.build_context(data, parent_data)
    except Exception as e:
        logger.error(f'change report context failed; printing without highlights: {type(e).__name__}')
    return True, kwargs


def render_with_playwright(template_path: str, data: dict, output_type: str = "pdf"):
    """Synchronous wrapper for the async Playwright render function."""
    return asyncio.run(render_with_playwright_async(template_path, data, output_type))

def render_many_with_playwright(template_path: str, data_list: list, output_type: str = "pdf"):
    """Synchronous wrapper: render many data sets with one browser launch."""
    return asyncio.run(render_many_with_playwright_async(template_path, data_list, output_type))

def render_document_with_playwright(**kwargs) -> tuple:
    """Render document using Playwright and store result in kwargs."""
    logger.verbose('inside render_document_with_playwright()')
    
    try:
        payload = kwargs.get('payload', {})
        template_name = payload.get('template')
        data = payload.get('data')
        options = payload.get('options', {})
        output_type = options.get('type', 'pdf').lower()
        
        # Check if template exists in templates folder
        # Get the absolute path to the templates directory
        current_dir = Path(__file__).parent.parent  # Go up to prohibition_web_svc directory
        template_path = current_dir / "templates" / template_name
        if not template_path.exists():
            kwargs['error'] = {
                'error_code': ErrorCode.P01,
                'error_details': f"Template '{template_name}' not found in templates folder",
                'event_type': EVENT_TYPE,
                'func': render_document_with_playwright,
            }
            return False, kwargs
        
        if data.get('print_options', {}).get('type') == 'all':
            return generate_all_PDFs(**kwargs)
        else:
            # Render the document
            success, content = render_with_playwright(str(template_path), data, output_type)
        
        if success:
            kwargs['rendered_content'] = content
            kwargs['content_type'] = 'text/html' if output_type == 'html' else 'application/pdf'
            kwargs['filename'] = options.get('filename', 
                template_name.replace('.html', '.pdf' if output_type == 'pdf' else '.html'))
        
            return True, kwargs
        else:
            kwargs['error'] = {
                'error_code': ErrorCode.P02,
                'error_details': f"Rendering failed: {content.decode('utf-8') if isinstance(content, bytes) else content}",
                'event_type': EVENT_TYPE,
                'func': render_document_with_playwright,
            }
            return False, kwargs
        
    except Exception as e:
        logger.error(e)
        kwargs['error'] = {
            'error_code': ErrorCode.P02,
            'error_details': str(e),
            'event_type': EVENT_TYPE,
            'func': render_document_with_playwright,
        }
        return False, kwargs

def generate_all_PDFs(**kwargs) -> tuple:
    payload = kwargs.get('payload', {})
    if payload.get('options', {}).get('type') != 'pdf':
        kwargs['error'] = {
            'error_code': ErrorCode.P02,
            'error_details': 'Download all is only available for PDF format',
            'event_type': EVENT_TYPE,
            'func': generate_all_PDFs,
        }
        return False, kwargs

    data = payload.get('data', {})
    collision_case_no = data.get('collision_case_num')
    police_file_num = data.get('police_file_num')
    date_collision = helper.format_date_iso(data.get('date_collision'), '%Y%m%d')

    result, kwargs = mv6020_helper.generate_all_PDF_attachments(**kwargs)
    if result:
        # Create zip file from attachments
        attachments = kwargs.get('attachments', [])
        if attachments:
            content = generate_zip_file(attachments)
            kwargs['rendered_content'] = content
            kwargs['content_type'] = 'application/zip'
            kwargs['filename'] = f"MV6020_{collision_case_no}_{police_file_num}_{date_collision}_All_PDF.zip"
            return True, kwargs
        else:
            content = "No attachments found"
    else:
        content = kwargs.get('error', {}).get('error_details', 'Failed to generate PDF attachments')    

    kwargs['error'] = {
        'error_code': ErrorCode.P02,
        'error_details': f"Rendering failed: {content.decode('utf-8') if isinstance(content, bytes) else content}",
        'event_type': EVENT_TYPE,
        'func': generate_all_PDFs,
    }
    return False, kwargs

def generate_zip_file(attachments):
    zip_buffer = BytesIO()
    with ZipFile(zip_buffer, 'w') as zip_file:
        for attachment in attachments:
            filename = attachment.get('filename', 'document.pdf')
            file_content = attachment.get('content', b'')
            encoding = attachment.get('encoding')

            if isinstance(file_content, str):
                if encoding == 'base64':
                    file_content = base64.b64decode(file_content)
                else:
                    file_content = file_content.encode('utf-8')
            elif encoding == 'base64' and isinstance(file_content, (bytes, bytearray)):
                file_content = base64.b64decode(file_content)
                    
            zip_file.writestr(filename, file_content)
            
    content = zip_buffer.getvalue()
    return content

def return_rendered_response(**kwargs) -> tuple:
    """Return the rendered content as Flask Response."""
    logger.verbose('inside return_rendered_response()')
    
    try:
        content = kwargs.get('rendered_content')
        content_type = kwargs.get('content_type', 'application/pdf')
        filename = kwargs.get('filename', 'document.pdf')
        
        response = Response(
            content,
            mimetype=content_type,
            headers={
                'Content-Disposition': f'inline; filename={filename}',
                'Content-Type': content_type + ('; charset=utf-8' if content_type == 'text/html' else '')
            }
        )
        
        kwargs['response'] = response
        return True, kwargs
        
    except Exception as e:
        logger.error(e)
        kwargs['error'] = {
            'error_code': ErrorCode.P02,
            'error_details': str(e),
            'event_type': EVENT_TYPE,
            'func': return_rendered_response,
        }
        return False, kwargs


def log_payload_to_splunk(**kwargs) -> tuple:
    try:
        request = kwargs.get('request')
        payload = request.get_json()
        payload = copy.deepcopy(payload)
        payload_masked = mv6020_helper.mask_collision_sensitive_data(payload)
        # change report previews also carry the parent revision
        if isinstance(payload_masked.get('parentData'), dict):
            payload_masked['parentData'] = mv6020_helper.mask_collision_sensitive_data(payload_masked['parentData'])
        kwargs['splunk_data'] = {
            'event': 'print request received',
            'request_id': kwargs.get('request_id', ''),
            'user_guid': kwargs.get('user_guid', ''),
            'username': kwargs.get('username', ''),
            'payload': payload_masked
        }
    except Exception as e:
        logger.error(e)
    return True, kwargs

map_template_to_form_type = {
    'mv6020.html': 'MV6020',
    # Add more mappings as needed
}
def update_form_printed_status(**kwargs) -> tuple:
    """Update the form's printed and status in the database."""
    logger.verbose('inside update_form_printed_status()')
    
    try:
        payload: PrintRequestPayload = kwargs.get('payload')
        form_type = map_template_to_form_type.get(payload['template'])
        if not form_type:
            logger.warning(f"Template {payload['template']} not mapped to a form type")
            return True, kwargs  # Nothing to update

        user_guid = payload['data'].get('completed_by_id', kwargs.get('user_guid', ''))
        form_number = payload['data'].get('form_number') or payload['data'].get('collision_case_num')
        printed_timestamp = datetime.now()
        
        if not form_number:
            logger.warning("No form_number provided in payload data")
            return True, kwargs  # Nothing to update
        
        from python.prohibition_web_svc.middleware import form_middleware
        
        success = form_middleware.update_form_status(
            form_type=form_type,
            form_number=form_number,
            user_guid=user_guid,
            printed_timestamp=printed_timestamp
        )
        
        if success:
            db.session.commit()
        
    except Exception as e:
        logger.error(e)
        kwargs['error'] = {
            'error_code': ErrorCode.P02,
            'error_details': str(e),
            'event_type': EVENT_TYPE,
            'func': update_form_printed_status,
        }
    finally:
        return True, kwargs