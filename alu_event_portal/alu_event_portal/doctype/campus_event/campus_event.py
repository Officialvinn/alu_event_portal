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
        if self.workflow_state == 'Approved' and not self.event_poster:
            self.generate_poster()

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

    def generate_template_poster(self):
        try:
            import imgkit
            from frappe.utils import formatdate

            # Fetch club branding
            club = None
            try:
                club = frappe.get_doc('Club', self.organised_by)
            except Exception:
                pass

            # Get Claude creative details with club branding
            details = self._get_claude_poster_details(club)

            # Use club colors if available, otherwise use Claude suggestion
            if club and club.primary_color:
                accent_color = club.primary_color
            elif details:
                accent_color = details.get('accent_color', '#00B4D8')
            else:
                accent_color = '#00B4D8'

            if club and club.secondary_color:
                secondary_color = club.secondary_color
            else:
                secondary_color = '#F5A623'

            tagline = details.get('tagline', 'Join us for this amazing event!') if details else 'Join us for this amazing event!'
            emoji = details.get('emoji', '🎉') if details else '🎉'
            mood = details.get('mood', 'Exciting') if details else 'Exciting'

            # Use club poster style for background
            if club and club.poster_style == 'Minimalist':
                bg_color = '#FFFFFF'
                text_color = '#1B1464'
                border = f'border: 3px solid {accent_color};'
            elif club and club.poster_style == 'Bold':
                bg_color = accent_color
                text_color = '#FFFFFF'
                border = ''
            elif club and club.poster_style == 'Corporate':
                bg_color = '#1a1a2e'
                text_color = '#FFFFFF'
                border = ''
            else:
                bg_color = '#1B1464'
                text_color = '#FFFFFF'
                border = ''

            formatted_date = formatdate(self.event_date, 'EEEE, MMMM d, yyyy')
            start = str(self.start_time)[:5] if self.start_time else ''
            end = str(self.end_time)[:5] if self.end_time else ''

            # Club logo HTML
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
    {border}
  }}
  .poster {{
    width: 1080px;
    height: 1080px;
    position: relative;
    display: flex;
    flex-direction: column;
    padding: 60px;
  }}
  .top-bar {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: 50px;
  }}
  .alu-logo {{
    background: {secondary_color};
    color: #1B1464;
    font-weight: 900;
    font-size: 28px;
    padding: 10px 20px;
    border-radius: 8px;
    letter-spacing: 2px;
  }}
  .mood-badge {{
    background: {accent_color};
    color: white;
    font-weight: 700;
    font-size: 14px;
    padding: 6px 16px;
    border-radius: 50px;
    letter-spacing: 2px;
    text-transform: uppercase;
  }}
  .club-name {{
    font-size: 16px;
    color: {'rgba(0,0,0,0.5)' if bg_color == '#FFFFFF' else 'rgba(255,255,255,0.7)'};
    font-weight: 500;
    margin-bottom: 12px;
  }}
  .event-emoji {{
    font-size: 60px;
    margin-bottom: 16px;
    display: block;
  }}
  .divider {{
    width: 80px;
    height: 4px;
    background: {accent_color};
    margin-bottom: 24px;
    border-radius: 2px;
  }}
  .event-type {{
    font-size: 14px;
    font-weight: 700;
    letter-spacing: 4px;
    text-transform: uppercase;
    color: {accent_color};
    margin-bottom: 16px;
  }}
  .event-name {{
    font-size: 68px;
    font-weight: 900;
    line-height: 1.05;
    margin-bottom: 16px;
    max-width: 900px;
    color: {text_color};
  }}
  .tagline {{
    font-size: 22px;
    color: {accent_color};
    font-weight: 500;
    font-style: italic;
    margin-bottom: 40px;
    max-width: 700px;
  }}
  .details {{
    display: flex;
    flex-direction: column;
    gap: 16px;
    margin-top: auto;
  }}
  .detail-item {{
    display: flex;
    align-items: center;
    gap: 16px;
    font-size: 22px;
    color: {text_color};
  }}
  .detail-icon {{
    width: 40px;
    height: 40px;
    background: {accent_color};
    border-radius: 50%;
    display: flex;
    align-items: center;
    justify-content: center;
    font-size: 18px;
    flex-shrink: 0;
  }}
  .bottom-bar {{
    margin-top: 40px;
    padding-top: 20px;
    border-top: 1px solid {'rgba(0,0,0,0.1)' if bg_color == '#FFFFFF' else 'rgba(255,255,255,0.15)'};
    display: flex;
    justify-content: space-between;
    align-items: center;
  }}
  .bottom-text {{
    font-size: 13px;
    color: {'rgba(0,0,0,0.3)' if bg_color == '#FFFFFF' else 'rgba(255,255,255,0.4)'};
    letter-spacing: 2px;
    text-transform: uppercase;
  }}
  .circle1 {{
    position: absolute;
    width: 500px;
    height: 500px;
    border-radius: 50%;
    border: 80px solid {'rgba(0,0,0,0.03)' if bg_color == '#FFFFFF' else 'rgba(255,255,255,0.03)'};
    top: -150px;
    right: -150px;
  }}
  .circle2 {{
    position: absolute;
    width: 300px;
    height: 300px;
    border-radius: 50%;
    background: {accent_color};
    opacity: 0.05;
    bottom: 80px;
    right: 40px;
  }}
  .accent-bar {{
    position: absolute;
    left: 0;
    top: 0;
    width: 12px;
    height: 100%;
    background: {accent_color};
  }}
</style>
</head>
<body>
<div class="poster">
  <div class="accent-bar"></div>
  <div class="circle1"></div>
  <div class="circle2"></div>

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

  <div class="details">
    <div class="detail-item">
      <div class="detail-icon">📅</div>
      <div class="detail-text">{formatted_date}</div>
    </div>
    <div class="detail-item">
      <div class="detail-icon">⏰</div>
      <div class="detail-text">{start} — {end}</div>
    </div>
    <div class="detail-item">
      <div class="detail-icon">📍</div>
      <div class="detail-text">{self.venue}, African Leadership University</div>
    </div>
  </div>

  <div class="bottom-bar">
    <div class="bottom-text">African Leadership University • Kigali, Rwanda</div>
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
                'zoom': '1'
            }
            imgkit.from_file(temp_html, temp_img, options=options)

            with open(temp_img, 'rb') as f:
                image_content = f.read()

            # Delete old poster first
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

            file_doc = frappe.get_doc({
                'doctype': 'File',
                'file_name': f'{self.name}_poster.png',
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
                    new_event.insert()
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
