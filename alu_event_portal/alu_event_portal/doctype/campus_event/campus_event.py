import frappe
import requests
import base64
import os
from frappe.model.document import Document
from frappe.utils import today, add_days, getdate

class CampusEvent(Document):
    def on_submit(self):
        if self.is_recurring and not self.parent_event:
            self.generate_recurring_instances()

    def on_update_after_submit(self):
        if self.status == 'Approved' and not self.event_poster:
            # Auto-poster disabled: leaders generate posters on demand via
            # the AI poster tool (alu_event_portal.api.generate_ai_poster).
            # Wrapped so a poster failure can never block approval.
            try:
                self.generate_poster()
            except Exception as e:
                frappe.log_error(f'Auto poster skipped: {e}', 'Campus Event')

    def validate(self):
        """Enforce that status transitions respect roles.
        Without this, Club Leaders can set status='Approved' themselves
        because status is a plain Select field with write permission."""

        # Internal flag bypass: generate_recurring_instances sets this when
        # creating child instances; the parent's approval is authoritative.
        if frappe.flags.get('creating_recurring_instance'):
            return

        # Administrative contexts (migrations, fixtures, install scripts)
        if frappe.flags.get('in_install') or frappe.flags.get('in_migrate'):
            return

        privileged_statuses = {
            'Approved', 'Venue Conflict', 'Schedule Conflict', 'Permanently Rejected'
        }
        allowed_roles = {'Student Life', 'System Manager', 'Administrator'}

        if self.is_new():
            if self.status in privileged_statuses:
                roles = set(frappe.get_roles(frappe.session.user))
                if not (roles & allowed_roles):
                    frappe.throw(
                        f"Only Student Life can create events with status '{self.status}'.",
                        frappe.PermissionError,
                    )
            return

        old = self.get_doc_before_save()
        if old is None or old.status == self.status:
            return

        if self.status in privileged_statuses:
            roles = set(frappe.get_roles(frappe.session.user))
            if not (roles & allowed_roles):
                frappe.throw(
                    f"Only Student Life can set status to '{self.status}'.",
                    frappe.PermissionError,
                )

    def generate_poster(self):
        try:
            poster_generated = False

            # Try OpenAI first
            openai_key = frappe.conf.get('openai_api_key')
            if openai_key:
                try:
                    club = frappe.get_doc('Club', self.organised_by)
                    prompt = self._build_ai_prompt(club)

                    response = requests.post(
                        'https://api.openai.com/v1/images/generations',
                        headers={
                            'Authorization': f'Bearer {openai_key}',
                            'Content-Type': 'application/json'
                        },
                        json={
                            'model': 'gpt-image-1',
                            'prompt': prompt,
                            'n': 1,
                            'size': '1024x1024'
                        },
                        timeout=30
                    )
                    if response.status_code == 200:
                        data = response.json()
                        if 'data' in data and len(data['data']) > 0:
                            image_data = data['data'][0].get('b64_json')
                            if image_data:
                                file_doc = frappe.get_doc({
                                    'doctype': 'File',
                                    'file_name': f'{self.name}_ai_poster.png',
                                    'attached_to_doctype': 'Campus Event',
                                    'attached_to_name': self.name,
                                    'attached_to_field': 'event_poster',
                                    'content': image_data,
                                    'decode': True
                                })
                                file_doc.insert()
                                frappe.db.set_value('Campus Event', self.name, 'event_poster', file_doc.file_url)
                                frappe.db.commit()
                                poster_generated = True
                                self._copy_poster_to_instances(file_doc.file_url)
                except Exception as e:
                    frappe.log_error(f'OpenAI poster failed: {str(e)}')

            if not poster_generated:
                self.generate_template_poster()

        except Exception as e:
            frappe.log_error(f'Poster generation failed: {str(e)}')

    def _build_ai_prompt(self, club):
        base = f"Create a professional event poster for '{self.event_name}' organized by {self.organised_by} at African Leadership University in Kigali Rwanda. Date: {self.event_date}. Venue: {self.venue}."

        if club.primary_color:
            base += f" Use EXACTLY these brand colors: primary color {club.primary_color}"
            if club.secondary_color:
                base += f", secondary color {club.secondary_color}"
            base += "."

        if club.poster_style:
            base += f" Style: {club.poster_style}."

        if club.brand_description:
            base += f" Brand guidelines: {club.brand_description}."
        else:
            base += " Style: modern, vibrant, professional, African aesthetic."

        return base

    def _get_gemini_poster_details(self, club=None):
        try:
            api_key = frappe.conf.get('google_ai_key')
            if not api_key:
                return None

            # Build club branding context
            branding = ""
            if club:
                if club.primary_color:
                    branding += f"\nClub primary color: {club.primary_color}"
                if club.secondary_color:
                    branding += f"\nClub secondary color: {club.secondary_color}"
                if club.poster_style:
                    branding += f"\nClub poster style: {club.poster_style}"
                if club.brand_description:
                    branding += f"\nClub brand guidelines: {club.brand_description}"

            prompt = f"""You are a creative event designer. Given this event information, generate a JSON response with creative poster details.

Event: {self.event_name}
Club: {self.organised_by}
Date: {self.event_date}
Venue: {self.venue}
Description: {self.description or 'A campus event at ALU'}
{branding}

Respond ONLY with valid JSON in this exact format, no other text:
{{
    "tagline": "A short punchy tagline for the event (max 8 words)",
    "accent_color": "A hex color code that fits the event mood{' - use the club primary color if provided' if club and club.primary_color else ''}",
    "emoji": "A single relevant emoji for the event",
    "mood": "One word describing the event mood (e.g. Energetic, Professional, Creative, Fun)"
}}"""

            response = requests.post(
                f'https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent?key={api_key}',
                headers={'Content-Type': 'application/json'},
                json={
                    'contents': [{
                        'parts': [{'text': prompt}]
                    }]
                },
                timeout=15
            )

            if response.status_code == 200:
                text = response.json()['candidates'][0]['content']['parts'][0]['text']
                text = text.strip()
                if text.startswith('```'):
                    text = text.split('```')[1]
                    if text.startswith('json'):
                        text = text[4:]
                import json
                return json.loads(text.strip())
        except Exception as e:
            frappe.log_error(f'Gemini details failed: {str(e)}')
        return None

    def _get_claude_poster_details(self, club=None):
        try:
            api_key = frappe.conf.get('claude_api_key')
            if not api_key:
                return None

            # Build club branding context
            branding = ""
            if club:
                if club.primary_color:
                    branding += f"\nClub primary color: {club.primary_color}"
                if club.secondary_color:
                    branding += f"\nClub secondary color: {club.secondary_color}"
                if club.poster_style:
                    branding += f"\nClub poster style: {club.poster_style}"
                if club.brand_description:
                    branding += f"\nClub brand guidelines: {club.brand_description}"

            prompt = f"""You are a creative event designer. Given this event information, generate a JSON response with creative poster details.

Event: {self.event_name}
Club: {self.organised_by}
Date: {self.event_date}
Venue: {self.venue}
Description: {self.description or 'A campus event at ALU'}
{branding}

Respond ONLY with valid JSON in this exact format, no other text:
{{
    "tagline": "A short punchy tagline for the event (max 8 words)",
    "accent_color": "A hex color code that fits the event mood{' - use the club primary color if provided' if club and club.primary_color else ''}",
    "emoji": "A single relevant emoji for the event",
    "mood": "One word describing the event mood (e.g. Energetic, Professional, Creative, Fun)"
}}"""

            response = requests.post(
                'https://api.anthropic.com/v1/messages',
                headers={
                    'x-api-key': api_key,
                    'anthropic-version': '2023-06-01',
                    'content-type': 'application/json',
                },
                json={
                    'model': 'claude-haiku-4-5-20251001',
                    'max_tokens': 200,
                    'messages': [{'role': 'user', 'content': prompt}]
                },
                timeout=15
            )

            if response.status_code == 200:
                text = response.json()['content'][0]['text'].strip()
                if text.startswith('```'):
                    text = text.split('```')[1]
                    if text.startswith('json'):
                        text = text[4:]
                import json
                return json.loads(text.strip())
            else:
                frappe.log_error(
                    f'Claude API returned {response.status_code}: {response.text[:500]}',
                    'Claude Poster Details'
                )
        except Exception as e:
            frappe.log_error(f'Claude details failed: {str(e)}', 'Claude Poster Details')
        return None

    def _copy_poster_to_instances(self, poster_url):
        try:
            instances = frappe.get_all('Campus Event',
                filters={'parent_event': self.name},
                fields=['name']
            )
            for instance in instances:
                frappe.db.set_value('Campus Event', instance.name, 'event_poster', poster_url)
            frappe.db.commit()
        except Exception as e:
            frappe.log_error(f'Copy poster to instances failed: {str(e)}')

    @frappe.whitelist()
    def generate_template_poster(self):
        try:
            import imgkit
            import time
            from frappe.utils import formatdate

            # Fetch club branding
            club = None
            try:
                club = frappe.get_doc('Club', self.organised_by)
            except Exception:
                pass

            # Get Claude creative details with club branding
            details = self._get_claude_poster_details(club)

            tagline = details.get('tagline', 'Join us for this amazing event!') if details else 'Join us for this amazing event!'
            emoji = details.get('emoji', 'CALENDAR') if details else 'CALENDAR'
            mood = details.get('mood', 'Exciting') if details else 'Exciting'

            # --- Color scheme derived from Claude's accent_color ---------------
            def _hex_to_rgb(h):
                h = (h or '').lstrip('#')
                if len(h) != 6:
                    return (27, 20, 100)
                try:
                    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
                except Exception:
                    return (27, 20, 100)

            def _rgb_to_hex(rgb):
                return '#%02x%02x%02x' % tuple(max(0, min(255, int(c))) for c in rgb)

            def _luminance(rgb):
                r, g, b = [c / 255.0 for c in rgb]
                return 0.2126 * r + 0.7152 * g + 0.0722 * b

            def _darken(rgb, f=0.78):
                return tuple(c * f for c in rgb)

            def _tint(rgb, f=0.20):
                return tuple(c + (255 - c) * f for c in rgb)

            if club and club.primary_color:
                accent_hex = club.primary_color
            elif details and details.get('accent_color'):
                accent_hex = details.get('accent_color')
            else:
                accent_hex = '#003087'

            accent_rgb = _hex_to_rgb(accent_hex)
            accent_hex = _rgb_to_hex(accent_rgb)

            bg_rgb = _darken(accent_rgb, 0.80)
            bg_color = _rgb_to_hex(bg_rgb)
            is_light_bg = _luminance(bg_rgb) > 0.55
            text_color = '#1B1464' if is_light_bg else '#FFFFFF'
            shape_color = _rgb_to_hex(_tint(accent_rgb, 0.30))
            accent_color = accent_hex
            muted = 'rgba(0,0,0,0.45)' if is_light_bg else 'rgba(255,255,255,0.7)'
            faint = 'rgba(0,0,0,0.08)' if is_light_bg else 'rgba(255,255,255,0.08)'
            faint_line = 'rgba(0,0,0,0.12)' if is_light_bg else 'rgba(255,255,255,0.15)'

            logo_bg = '#6B84B0'

            formatted_date = formatdate(self.event_date, 'EEEE, MMMM d, yyyy')
            start = str(self.start_time)[:5] if self.start_time else ''
            end = str(self.end_time)[:5] if self.end_time else ''

            description = (self.description or '').strip()
            import re
            description = re.sub(r'<[^>]+>', ' ', description)
            description = re.sub(r'\s+', ' ', description).strip()
            if len(description) > 220:
                description = description[:217].rsplit(' ', 1)[0] + '...'
            description_html = (
                f'<div class="description">{frappe.utils.escape_html(description)}</div>'
                if description else ''
            )

            logo_html = ''
            if club and club.club_logo:
                logo_url = f'http://alu.site:8000{club.club_logo}'
                logo_html = f'<img src="{logo_url}" style="height:50px; object-fit:contain;" />'

            html = f"""
<!DOCTYPE html>
<html>
<head>
<meta charset="UTF-8">
<style>
  * {{ margin: 0; padding: 0; box-sizing: border-box; }}
  body {{
    width: 1080px;
    height: 1080px;
    font-family: 'Segoe UI', Arial, sans-serif;
    background: {bg_color};
    color: {text_color};
    overflow: hidden;
  }}
  .poster {{
    width: 1080px;
    height: 1080px;
    position: relative;
    display: flex;
    flex-direction: column;
    padding: 72px;
    z-index: 2;
  }}
  .accent-bar {{
    position: absolute;
    left: 0; top: 0;
    width: 14px; height: 100%;
    background: {accent_color};
    z-index: 3;
  }}
  .shape {{ position: absolute; z-index: 1; }}
  .blob1 {{
    width: 620px; height: 620px; border-radius: 50%;
    border: 90px solid {faint};
    top: -220px; right: -200px;
  }}
  .blob2 {{
    width: 360px; height: 360px; border-radius: 50%;
    background: {shape_color}; opacity: 0.10;
    bottom: -90px; left: -80px;
  }}
  .blob3 {{
    width: 180px; height: 180px; border-radius: 50%;
    background: {accent_color}; opacity: 0.16;
    top: 180px; right: 120px;
  }}
  .ring {{
    width: 240px; height: 240px; border-radius: 50%;
    border: 14px solid {shape_color}; opacity: 0.18;
    bottom: 160px; right: -60px;
  }}
  .tri {{
    width: 0; height: 0;
    border-left: 90px solid transparent;
    border-right: 90px solid transparent;
    border-bottom: 150px solid {shape_color}; opacity: 0.12;
    top: 60px; left: 380px; transform: rotate(18deg);
  }}
  .bar-deco {{
    width: 300px; height: 14px; border-radius: 7px;
    background: {accent_color}; opacity: 0.5;
    bottom: 300px; left: 72px;
  }}
  .top-bar {{
    display: flex; justify-content: space-between; align-items: center;
    margin-bottom: 28px;
  }}
  .alu-logo {{
    background: {logo_bg}; color: #1B1464;
    font-weight: 900; font-size: 30px;
    padding: 12px 22px; border-radius: 10px; letter-spacing: 2px;
  }}
  .mood-badge {{
    background: {accent_color}; color: #fff;
    font-weight: 700; font-size: 15px;
    padding: 8px 18px; border-radius: 50px;
    letter-spacing: 2px; text-transform: uppercase;
  }}
  .club-name {{
    font-size: 20px; color: {muted}; font-weight: 500; margin-bottom: 14px;
  }}
  .event-emoji {{ font-size: 72px; margin-bottom: 18px; display: block; }}
  .divider {{
    width: 90px; height: 6px; background: {accent_color};
    margin-bottom: 26px; border-radius: 3px;
  }}
  .event-type {{
    font-size: 15px; font-weight: 700; letter-spacing: 5px;
    text-transform: uppercase; color: {accent_color}; margin-bottom: 18px;
  }}
  .event-name {{
    font-size: 92px; font-weight: 900; line-height: 1.0;
    margin-bottom: 22px; max-width: 920px; color: {text_color};
  }}
  .tagline {{
    font-size: 30px; color: {accent_color}; font-weight: 500;
    font-style: italic; margin-bottom: 32px; max-width: 760px;
  }}
  .description {{
    font-size: 24px; line-height: 1.6; color: {text_color};
    opacity: 0.92; max-width: 780px; margin-bottom: auto;
  }}
  .details {{ display: flex; flex-direction: column; gap: 18px; margin-top: 40px; }}
  .detail-item {{ display: flex; align-items: center; gap: 18px; font-size: 26px; color: {text_color}; }}
  .detail-icon {{
    width: 46px; height: 46px; background: {accent_color}; border-radius: 50%;
    display: flex; align-items: center; justify-content: center;
    font-size: 20px; flex-shrink: 0;
  }}
  .bottom-bar {{
    margin-top: 36px; padding-top: 22px; border-top: 1px solid {faint_line};
    display: flex; justify-content: space-between; align-items: center;
  }}
  .bottom-text {{
    font-size: 14px; color: {muted};
    letter-spacing: 2px; text-transform: uppercase;
  }}
</style>
</head>
<body>
<div class="accent-bar"></div>
<div class="shape blob1"></div>
<div class="shape blob2"></div>
<div class="shape blob3"></div>
<div class="shape ring"></div>
<div class="shape tri"></div>
<div class="shape bar-deco"></div>

<div class="poster">
  <div class="top-bar">
    <div class="alu-logo">ALU</div>
    {logo_html}
    <div class="mood-badge">{mood}</div>
  </div>

  <div class="club-name">{self.organised_by}</div>
  <span class="event-emoji">{emoji}</span>
  <div class="event-type">Campus Event</div>
  <div class="divider"></div>
  <div class="event-name">{self.event_name}</div>
  <div class="tagline">"{tagline}"</div>
  {description_html}

  <div class="details">
    <div class="detail-item">
      <div class="detail-icon">DATE</div>
      <div class="detail-text">{formatted_date}</div>
    </div>
    <div class="detail-item">
      <div class="detail-icon">TIME</div>
      <div class="detail-text">{start} &mdash; {end}</div>
    </div>
    <div class="detail-item">
      <div class="detail-icon">PLACE</div>
      <div class="detail-text">{self.venue}, African Leadership University</div>
    </div>
  </div>

  <div class="bottom-bar">
    <div class="bottom-text">African Leadership University &bull; Kigali, Rwanda</div>
    <div class="bottom-text">ALU Event Portal</div>
  </div>
</div>
</body>
</html>
"""
            temp_html = f'/tmp/{self.name}_poster.html'
            temp_img = f'/tmp/{self.name}_poster.png'

            with open(temp_html, 'w') as f:
                f.write(html)

            options = {
                'width': '1080',
                'height': '1080',
                'disable-smart-width': '',
                'zoom': '1',
                'enable-local-file-access': ''
            }
            imgkit.from_file(temp_html, temp_img, options=options)

            with open(temp_img, 'rb') as f:
                image_content = f.read()

            old_files = frappe.get_all('File',
                filters={
                    'attached_to_name': self.name,
                    'attached_to_field': 'event_poster'
                },
                fields=['name']
            )
            for f in old_files:
                try:
                    frappe.delete_doc('File', f.name, force=True)
                except Exception:
                    pass

            cache_bust = int(time.time())
            new_file_name = f'{self.name}_poster_{cache_bust}.png'

            file_doc = frappe.get_doc({
                'doctype': 'File',
                'file_name': new_file_name,
                'attached_to_doctype': 'Campus Event',
                'attached_to_name': self.name,
                'attached_to_field': 'event_poster',
                'content': base64.b64encode(image_content).decode('utf-8'),
                'decode': True
            })
            file_doc.insert()

            frappe.db.set_value('Campus Event', self.name, 'event_poster', file_doc.file_url)
            frappe.db.commit()

            self._copy_poster_to_instances(file_doc.file_url)

            os.remove(temp_html)
            os.remove(temp_img)

        except Exception as e:
            frappe.log_error(f'Template poster failed: {str(e)}')

    def generate_recurring_instances(self):
        if not self.recurring_days or not self.recurrence_end_date:
            return

        days_map = {
            'monday': 0, 'tuesday': 1, 'wednesday': 2,
            'thursday': 3, 'friday': 4, 'saturday': 5, 'sunday': 6
        }

        recurring_days = [d.strip().lower() for d in self.recurring_days.split(',')]
        day_numbers = [days_map[d] for d in recurring_days if d in days_map]

        current_date = add_days(getdate(self.event_date), 1)
        end_date = getdate(self.recurrence_end_date)

        while current_date <= end_date:
            if current_date.weekday() in day_numbers:
                conflict = check_venue_availability(
                    venue=self.venue,
                    event_date=str(current_date),
                    start_time=self.start_time,
                    end_time=self.end_time
                )

                if not conflict.get('conflict'):
                    new_event = frappe.get_doc({
                        'doctype': 'Campus Event',
                        'event_name': f'{self.event_name} - {current_date.strftime("%d %b %Y")}',
                        'event_type': self.event_type,
                        'organised_by': self.organised_by,
                        'venue': self.venue,
                        'event_date': str(current_date),
                        'start_time': self.start_time,
                        'end_time': self.end_time,
                        'description': self.description,
                        'status': 'Approved',
                        'parent_event': self.name,
                        'event_poster': self.event_poster,
                        'docstatus': 1
                    })
                    frappe.flags['creating_recurring_instance'] = True
                    try:
                        new_event.insert()
                    finally:
                        frappe.flags['creating_recurring_instance'] = False
                else:
                    club_leader = frappe.db.get_value('Club', self.organised_by, 'club_leader')
                    if club_leader:
                        frappe.sendmail(
                            recipients=[club_leader],
                            subject=f'Recurring Event Conflict - {current_date}',
                            message=f'Your recurring event "{self.event_name}" could not be scheduled on {current_date} due to a venue conflict.'
                        )

            current_date = add_days(current_date, 1)


@frappe.whitelist()
def check_venue_availability(venue, event_date, start_time, end_time, event_name=None):
    filters = {
        'venue': venue,
        'event_date': event_date,
        'status': 'Approved',
        'docstatus': 1
    }

    if event_name and event_name != 'new-campus-event-1':
        filters['name'] = ['!=', event_name]

    existing_events = frappe.db.get_all('Campus Event',
        filters=filters,
        fields=['name', 'event_name', 'start_time', 'end_time']
    )

    for event in existing_events:
        existing_start = event.start_time
        existing_end = event.end_time

        if start_time < existing_end and end_time > existing_start:
            return {
                'conflict': True,
                'message': f'This venue is already booked for "{event.event_name}" from {existing_start} to {existing_end} on this date.'
            }

    return {
        'conflict': False,
        'message': 'Venue is available!'
    }