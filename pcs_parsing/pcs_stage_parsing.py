import pandas as pd
import re
import json
import time as time_sleep
from deep_translator import MyMemoryTranslator

from utils.web_parsing_utils import get_bs_html
from wikidata_functions.wikidata_get_info import get_rider_wikidata_id, get_stage_wikidata_id, get_team_wikidata_id

BASE_PCS_URL = "https://www.procyclingstats.com/"

PROFILES = {
    "icon profile p1 mg_rp4": "Flat",
    "icon profile p2 mg_rp4": "Hills, flat finish",
    "icon profile p3 mg_rp4": "Hills, uphill finish",
    "icon profile p4 mg_rp4": "Mountains, flat finish",
    "icon profile p5 mg_rp4": "Mountains, uphill finish",
}

pcs_id_cache = "pcs_parsing/cache/pcs_id_rider_cache.json"
rider_info_cache = "pcs_parsing/cache/rider_info_cache.json"
team_translation_cache = "pcs_parsing/cache/team_translations.json"


def _format_rider_name(raw_name: str) -> str:
    """Convert PCS 'LASTNAME Firstname' text to 'Firstname LASTNAME'."""
    tokens = raw_name.split()
    split_idx = 0
    for i, tok in enumerate(tokens):
        if tok.isupper():
            split_idx = i + 1
        else:
            break
    if 0 < split_idx < len(tokens):
        last_name = " ".join(tokens[:split_idx])
        first_name = " ".join(tokens[split_idx:])
        return f"{first_name} {last_name}"
    return raw_name


def _get_stage_base_slug(html_content, stage_url=None):
    """Extract canonical stage path like 'race/tour-de-france-1947-stage-1'."""
    first_tab = html_content.select_one("ul.unitTabs.unitTopnav a.resultNav[href]")
    if first_tab:
        return first_tab["href"].lstrip("/")

    canonical = html_content.find("link", rel="canonical")
    if canonical and canonical.get("href"):
        href = canonical["href"].replace(BASE_PCS_URL, "").lstrip("/")
        return re.sub(r"/(results|route)(/.*)?$", "", href)

    if stage_url:
        href = stage_url.replace(BASE_PCS_URL, "").lstrip("/")
        return re.sub(r"/(results|route)(/.*)?$", "", href)

    return None


def fetch_stage_pcs_id(html_content, stage_url=None):
    # Legacy hidden input if present
    race_id_input = html_content.find("input", {"name": "race_id"})
    if race_id_input and race_id_input.get("value"):
        return race_id_input["value"]

    stage_slug = _get_stage_base_slug(html_content, stage_url)
    if not stage_slug:
        return None

    # Primary: /live/race-events contains <input type="hidden" name="id" value="..."/>
    race_events_url = f"{BASE_PCS_URL}{stage_slug}/live/race-events"
    events_html = get_bs_html(race_events_url)
    id_input = events_html.find("input", {"name": "id"})
    if id_input and id_input.get("value"):
        return id_input["value"]

    # Fallback: /more/embed-results contains <a class="tabnav" data-id="...">Stage</a>
    embed_url = f"{BASE_PCS_URL}{stage_slug}/more/embed-results"
    embed_html = get_bs_html(embed_url)
    tab = embed_html.select_one("ul.tabs a.tabnav[data-id]")
    if tab:
        return tab["data-id"]

    return None


def fetch_stage_links(year):
    url = f"{BASE_PCS_URL}race/tour-de-france/{year}/route/stages"
    html_content = get_bs_html(url)

    raw_stage_links = html_content.find_all("option")
    parsed_stage_links = [
        tag['value']
        for tag in raw_stage_links
        if tag.has_attr('value') and str(year) in tag['value'] and "stage-" in tag['value']
    ]
    return parsed_stage_links


def create_stage_fetch_urls(year):
    stages_links = fetch_stage_links(year)
    stage_urls = [f"{BASE_PCS_URL}{link}" for link in stages_links]

    return stage_urls


def parse_html_for_metadata(html_content, stage_url=None):
    # Parse metadata
    info_dict = {}
    profile_class = None

    # New PCS layout: <div class="unitInfo lineh16"> -> <div class="lineh16">
    unit_info = html_content.find("div", class_="unitInfo")
    info_container = unit_info.find("div", class_="lineh16") if unit_info else None

    if info_container:
        for title_div in info_container.find_all("div", class_="bold"):
            key = title_div.get_text(strip=True).rstrip(":")
            val_parts = []
            sib = title_div.next_sibling
            while sib is not None:
                if getattr(sib, "name", None) == "br":
                    break
                if getattr(sib, "name", None) == "div":
                    if "bold" in (sib.get("class") or []):
                        break
                    if key == "Parcours type":
                        span_tag = sib.find("span", class_="profile")
                        if span_tag and span_tag.has_attr("class"):
                            profile_class = " ".join(span_tag["class"])
                    text = sib.get_text(strip=True)
                    if text:
                        val_parts.append(text)
                sib = sib.next_sibling

            if key != "Parcours type":
                info_dict[key] = " ".join(val_parts)
            elif val_parts and not profile_class:
                info_dict[key] = " ".join(val_parts)
    else:
        # Legacy fallback: <ul class="keyvalueList">
        info_list = html_content.find("ul", class_="keyvalueList")
        if info_list:
            for li in info_list.find_all("li"):
                title_div = li.find("div", class_="title")
                value_div = li.find("div", class_="value")
                if title_div and value_div:
                    key = title_div.get_text(strip=True).rstrip(":")
                    if key == "Parcours type":
                        span_tag = value_div.find("span")
                        if span_tag and span_tag.has_attr("class"):
                            profile_class = " ".join(span_tag["class"])
                    else:
                        info_dict[key] = value_div.get_text(strip=True)

    info_dict['stage_pcs_id'] = fetch_stage_pcs_id(html_content, stage_url)
    return info_dict, profile_class


def parse_detailed_key_events(key_events):
    detailed_key_events = []
    for link in key_events:
        full_url = f"{BASE_PCS_URL}{link}"
        html_content = get_bs_html(full_url)
        event_div = html_content.find("div", class_=lambda c: c and "keyeventcont" in c.lower())

        if event_div:
            # get_text strips nested HTML tags and normalizes spaces/non-breaking spaces
            key_event_text = event_div.get_text(separator=" ", strip=True)
            detailed_key_events.append(key_event_text)
    return detailed_key_events


def parse_html_for_key_events(html_content):
    key_events = []
    key_events_links = []

    key_events_section = html_content.find("h4", string=lambda t: t and "Key events" in t)

    if key_events_section:
        events_ul = key_events_section.find_next_sibling("ul")
        if events_ul:
            for li in events_ul.find_all("li"):
                a_tag = li.find("a")
                if a_tag:
                    key_events.append(a_tag.get_text(strip=True))
                    key_events_links.append(a_tag.get("href", ""))

    return key_events, parse_detailed_key_events(key_events_links)


def fetch_stage_metadata(html_content, stage_number, tdf_year, stage_url=None):
    stage_metadata = {}

    info_dict, profile_class = parse_html_for_metadata(html_content, stage_url=stage_url)
    key_events, detailed_key_events = parse_html_for_key_events(html_content)

    meta_desc = html_content.find("meta", attrs={"name": "description"})

    stage_metadata["stage_number"] = stage_number
    stage_metadata["stage_pcs_id"] = info_dict['stage_pcs_id']
    stage_metadata["stage_wikidata_id"] = get_stage_wikidata_id(stage_number, tdf_year)
    stage_metadata["date"] = info_dict.get("Date", "")
    stage_metadata["distance"] = info_dict.get("Distance", "")
    stage_metadata["profile"] = PROFILES[profile_class] if profile_class in PROFILES else info_dict.get("Parcours type", "")
    stage_metadata["vert_meters"] = info_dict.get("Vertical meters", "")
    stage_metadata["start_location"] = info_dict.get("Departure", "")
    stage_metadata["finish_location"] = info_dict.get("Arrival", "")
    stage_metadata['description'] = meta_desc.get('content', '') if meta_desc else ''
    stage_metadata["avg_speed"] = info_dict.get("Avg. speed winner", "")

    stage_metadata["won_how"] = info_dict.get("Won how", "")
    stage_metadata["key_events"] = key_events
    stage_metadata["detailed_key_events"] = detailed_key_events

    return stage_metadata


def fetch_rider_pcs_id(rider_url):
    with open(pcs_id_cache, 'r', encoding='utf-8') as f:
        pcs_ids = json.load(f)

    if rider_url in pcs_ids:
        return pcs_ids[rider_url]

    full_url = f"{BASE_PCS_URL}{rider_url}/statistics/overview"
    html_content = get_bs_html(full_url)

    rider_id = None
    rider_id_tag = html_content.find("div", class_="mt40 ar")
    if rider_id_tag:
        rider_id = rider_id_tag.get_text(strip=True).split('ID: ')[-1]
    else:
        for a_tag in html_content.find_all("a", href=True):
            m = re.search(r"[?&]id=(\d+)", a_tag["href"])
            if m:
                rider_id = m.group(1)
                break

    pcs_ids[rider_url] = rider_id

    with open(pcs_id_cache, 'w', encoding='utf-8') as f:
        json.dump(pcs_ids, f, indent=2)

    return pcs_ids[rider_url]

def get_team_translation(team_name: str) -> str:
    with open(team_translation_cache, 'r', encoding='utf-8') as f:
        team_translations = json.load(f)

    if team_name in team_translations:
        return team_translations[team_name]

    translator = MyMemoryTranslator(source="en-GB", target="fr-FR")  # or target="en"

    parts = [translator.translate(part.strip()) for part in team_name.split("/")]

    time_sleep.sleep(1)

    team_translations[team_name] = '/'.join(parts)

    with open(team_translation_cache, 'w', encoding='utf-8') as f:
        json.dump(team_translations, f, indent=2, ensure_ascii=False)

    return team_translations[team_name]

def cache_rider_team(rider_url, team, year):
    rider_index = rider_url.split('/')[-1]
    year_str = str(year)
    with open(rider_info_cache, 'r', encoding='utf-8') as f:
        rider_teams = json.load(f)

    if year_str in rider_teams and\
        rider_index in rider_teams[year_str] and\
            "team" in rider_teams[year_str][rider_index]:
        return

    if year_str not in rider_teams:
        rider_teams[year_str] = {}

    translated_team = get_team_translation(team)

    if rider_index not in rider_teams[year_str]:
        rider_teams[year_str][rider_index] = {"team": translated_team}

    if type(rider_teams[year_str][rider_index]) == dict:
        rider_teams[year_str][rider_index]["team"] = translated_team

    with open(rider_info_cache, 'w', encoding='utf-8') as f:
        json.dump(rider_teams, f, indent=2, ensure_ascii=False)


def fetch_stage_result_components(html_content, stage_number: int):
    top_tabs = html_content.select("ul.unitTabs.unitTopnav a.resultNav[href]")
    if top_tabs:
        components = []
        for idx, tab in enumerate(top_tabs):
            if idx == 0:
                components.append("stage")
            else:
                href = tab.attrs.get("href", "")
                marker = f"stage-{stage_number}-"
                if marker in href:
                    components.append(href.split(marker, 1)[-1])
                else:
                    components.append(href.rstrip("/").split("/")[-1])
        return components

    # Legacy fallback
    return ['stage'] + [
        res.attrs['href'].split('/')[-1].replace(f"stage-{stage_number}-", "")
        for res in html_content.find_all('a', class_="selectResultTab")[1:]
        if res.attrs.get('href')
    ]


def fetch_results_table_htmls(html_content):
    top_tabs = html_content.select("ul.unitTabs.unitTopnav a.resultNav[data-navid]")
    if top_tabs:
        tables = []
        for tab in top_tabs:
            navid = tab.get("data-navid")
            cont = html_content.find("div", class_="resultCont", attrs={"data-navid": navid})
            table = cont.find("table", class_="results") if cont else None
            tables.append(table)
        return tables

    # Legacy fallback
    return [
        t.find("table", class_="results")
        for t in html_content.find_all('div', class_="general")
        if t.find('table') is not None
    ]


def _build_column_index(table):
    """Map column header names to indices, keeping last index for duplicate headers (e.g. Timelag)."""
    headers = [th.get_text(strip=True) for th in table.select("thead th")]
    first_idx = {}
    last_idx = {}
    for i, h in enumerate(headers):
        if h not in first_idx:
            first_idx[h] = i
        last_idx[h] = i
    return headers, first_idx, last_idx


def fetch_stage_results(html_content, tdf_year: int, stage_number: int):
    wanted_results = fetch_stage_result_components(html_content, stage_number)
    tables = fetch_results_table_htmls(html_content)
    parsed_results = {}
    yellow_jersey_holder_wikidata_id = None

    for result_type, table in zip(wanted_results, tables):
        if table is None:
            continue
        parsed_results[result_type] = []
        headers, first_idx, last_idx = _build_column_index(table)
        rows = table.select("tbody tr")

        for row in rows:
            tds = row.find_all("td")
            if not tds:
                continue

            if "teams" in result_type:
                rnk_i = first_idx.get("#", first_idx.get("Rnk", 0))
                rnk = tds[rnk_i].get_text(strip=True) if rnk_i < len(tds) else None

                delta_span = row.find("span", class_=re.compile(r"delta-"))
                delta_td = delta_span.get_text(strip=True) if delta_span else None

                team_i = first_idx.get("Team")
                team_td = tds[team_i] if team_i is not None and team_i < len(tds) else row
                team_a = team_td.find("a")
                team = team_a.get_text(strip=True) if team_a else None
                team_url = team_a["href"] if team_a and team_a.has_attr("href") else None
                team_wiki_id = get_team_wikidata_id(team, tdf_year)

                class_i = first_idx.get("Class")
                team_class = tds[class_i].get_text(strip=True) if class_i is not None and class_i < len(tds) else None

                time_i = last_idx.get("Time")
                if time_i is not None and time_i < len(tds):
                    time_val = tds[time_i].get_text(strip=True) or None
                else:
                    hide_span = row.find("span", class_="hide")
                    time_val = hide_span.get_text(strip=True) if hide_span else None

                full_results = {
                    "Rnk": rnk,
                    "Delta": delta_td,
                    "Team": team,
                    "Class": team_class,
                    "Time": time_val,
                    "Team_URL": team_url,
                    "Team Wiki ID": team_wiki_id,
                }

                parsed_results[result_type].append(full_results)
            else:
                def cell_text(col_name, use_last=False):
                    idx_map = last_idx if use_last else first_idx
                    idx = idx_map.get(col_name)
                    if idx is not None and idx < len(tds):
                        return tds[idx].get_text(strip=True)
                    return None

                # 1. Rank & GC info
                rnk = cell_text("Rnk")
                gc_rank = cell_text("GC")

                # 2. Bib & Age
                bib = cell_text("BIB")
                age = cell_text("Age")

                # 3. Specialty
                specialty = cell_text("Specialty")

                # 4. Rider Name & Country
                rider_i = first_idx.get("Rider")
                rider_td = tds[rider_i] if rider_i is not None and rider_i < len(tds) else row.select_one("td.mb_w50, td.ridername")
                rider_a = rider_td.find("a") if rider_td else None
                if rider_a:
                    upper_span = rider_a.find("span", class_="uppercase")
                    if upper_span:
                        last_name = upper_span.get_text(strip=True)
                        first_name = rider_a.get_text(strip=True).replace(last_name, "").strip()
                        rider_name = f"{first_name} {last_name}"
                    else:
                        rider_name = _format_rider_name(rider_a.get_text(strip=True))
                    rider_url = rider_a.get("href")
                else:
                    rider_name = None
                    rider_url = None

                rider_pcs_id = fetch_rider_pcs_id(rider_url) if rider_url else None
                rider_wikidata_id = get_rider_wikidata_id(rider_pcs_id, tdf_year) if rider_pcs_id else None

                if row.find("span", class_=['svg_shirt', 'mx4'], attrs={'data-color': 'yellow'}) is not None:
                    yellow_jersey_holder_wikidata_id = rider_wikidata_id

                flag_span = rider_td.select_one("span.flag") if rider_td else None
                country = flag_span["class"][-1].upper() if flag_span and len(flag_span["class"]) > 1 else None

                # 5. Team
                team_a = row.select_one("td.cu600 a")
                team_name = team_a.get_text(strip=True) if team_a else cell_text("Team")
                team_wiki_id = get_team_wikidata_id(team_name, tdf_year)
                if rider_url:
                    cache_rider_team(rider_url, team_name, tdf_year)

                # 6. Bonus
                bonis_td = row.find("td", class_="ar cu600")
                bonis = bonis_td.get_text(strip=True) if bonis_td else None

                # 7. Time Handling (last 'Timelag' or 'Time' column avoids the GC timelag column)
                time_col = "Timelag" if "Timelag" in last_idx else "Time"
                time_i = last_idx.get(time_col)
                if time_i is not None and time_i < len(tds):
                    time_td = tds[time_i]
                    font_tag = time_td.find("font")
                    time_display = (font_tag.get_text(strip=True) if font_tag else time_td.get_text(strip=True)) or None
                else:
                    time_display = None

                # Extra handling
                pnt = cell_text("Pnt") if result_type in ['points', 'kom'] else None
                delta_span = row.find("span", class_=re.compile(r"delta-"))
                if delta_span is not None:
                    delta_pos = delta_span.get_text(strip=True) if result_type in ['gc', 'points', 'kom'] else None
                else:
                    delta_pos = "-"

                full_results = {
                    "Rnk": rnk,
                    "Rnk_Delta": delta_pos,
                    "GC": gc_rank,
                    "BIB": bib,
                    "Specialty": specialty,
                    "Age": age,
                    "Rider": rider_name,
                    "Country": country,
                    "Team": team_name,
                    "Team Wiki ID": team_wiki_id,
                    "Bonus": bonis,
                    "Pnt": pnt,
                    "Time_Display": time_display,
                    "Rider_URL": rider_url,
                    "Rider_PCS_ID": rider_pcs_id,
                    "Rider_Wikidata_ID": rider_wikidata_id
                }

                if result_type == 'stage':
                    full_results.pop("Pnt")
                    full_results.pop("Rnk_Delta")
                if result_type == 'gc':
                    full_results.pop("GC")
                    full_results.pop("Pnt")
                if result_type in ['teams', 'kom', 'points']:
                    full_results.pop("GC")
                    full_results.pop("Bonus")
                    full_results.pop("Time_Display")

                parsed_results[result_type].append(full_results)

    # Convert to DataFrame
    df_results = {}
    for result in parsed_results.keys():
        df_results[result] = pd.DataFrame(parsed_results[result])

    return df_results, yellow_jersey_holder_wikidata_id


def fetch_full_stage_data(stage_url, stage_number, tdf_year):
    html_content = get_bs_html(stage_url)
    stage_leaderboards, yellow_jersey_holder_wikidata_id = fetch_stage_results(html_content, tdf_year, stage_number)

    stage_metadata = fetch_stage_metadata(html_content, stage_number, tdf_year, stage_url=stage_url)
    stage_metadata['yellow_jersey_holder_wikidata_id'] = yellow_jersey_holder_wikidata_id

    stage_data = {
        'stage_general_info': stage_metadata,
        'stage_results': stage_leaderboards['stage']
    }

    if 'gc' in stage_leaderboards:
        stage_data['gc_results'] = stage_leaderboards['gc']
    if 'points' in stage_leaderboards:
        stage_data['points_results'] = stage_leaderboards['points']
    if 'kom' in stage_leaderboards:
        stage_data['kom_results'] = stage_leaderboards['kom']
    if 'teams' in stage_leaderboards:
        stage_data['teams_results'] = stage_leaderboards['teams']

    return stage_data
