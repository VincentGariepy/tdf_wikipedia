import os
import re
import tqdm
import json
import locale
import yaml
from pydantic import BaseModel, Field, create_model
from typing import Optional, List
from datetime import datetime
from functools import partial

from gallica_analysis.gallica_article_parsing import parse_str_index_datetime, SOURCES
from gallica_analysis.gallica_article_analysis import get_all_articles
from gallica_analysis.paths import (
    ANALYSIS_PROMPTS_PATH,
    DETAILED_DESCRIPTIONS_DIR,
    FORMATTED_DESCRIPTIONS_DIR,
    JOURNAL_METADATA_PATH,
    RIDER_INFO_CACHE_PATH,
    SOURCED_DESCRIPTIONS_DIR,
    SHORT_SUMMARIES_DIR,
    FORMATTED_SHORT_SUMMARIES_DIR
)
from utils.gemini_utils import get_response_with_model

with open(ANALYSIS_PROMPTS_PATH, "r") as file:
    prompt_config = yaml.safe_load(file)

with open(JOURNAL_METADATA_PATH, 'r', encoding='utf-8') as f:
    journal_metadata = json.load(f)


class ArticleMetadata(BaseModel):
    author: Optional[str] = Field(description="Author of the article")
    title: str = Field(description="Title of the article")

class ArticleSources(BaseModel):
    sources: dict[str, ArticleMetadata] = Field(description="Dict containig the section number as key and author and title as value")

    def print(self):
        for source in self.sources.keys():
            print(f"Section : {str(source)}, Author : {self.sources[source].author}, Title : {self.sources[source].title}")

def build_full_source(article_metadata: ArticleMetadata, 
                      page_num: str, 
                      ref_num: str, 
                      ark_id: str, 
                      date: str,
                      source: str
                    ) -> str:
    assert source in SOURCES

    try:
        locale.setlocale(locale.LC_TIME, "fr_FR.UTF-8")
    except locale.Error:
        # Fallback syntax for Windows systems
        locale.setlocale(locale.LC_TIME, "french")    

    formatted_date = datetime.strftime(parse_str_index_datetime(date), '%d %B %Y')
    
    if article_metadata.author is not None and article_metadata.author != "":
        return journal_metadata["journal"][source]['source_format_with_author'].format(
            author=article_metadata.author,
            title=article_metadata.title,
            page_num=page_num,
            ref_num=ref_num,
            ark_id=ark_id,
            str_date=formatted_date
        )
    else:
        return journal_metadata["journal"][source]['source_format_without_author'].format(
            title=article_metadata.title,
            page_num=page_num,
            ref_num=ref_num,
            ark_id=ark_id,
            str_date=formatted_date
        ) 


def get_source_article(
    article_entry_text: str,
    date: str,
    source: str,
    section_ids: Optional[List[str]] = None,
) -> ArticleSources:
    assert source in SOURCES 

    full_name = journal_metadata["journal"][source]['full_name']

    if section_ids:
        fields = {
            f"section_{sid.replace('.', '_')}": (
                ArticleMetadata,
                Field(alias=sid, description=f"Title and author for Section {sid}"),
            )
            for sid in section_ids
        }
        DynamicSourcesMap = create_model("DynamicSourcesMap", **fields)
        ResponseModel = create_model(
            "DynamicArticleSources",
            sources=(
                DynamicSourcesMap,
                Field(description="Dict containing each exact section number as key and author and title as value"),
            ),
        )
        section_hint = f" You MUST return an entry for every one of these exact section keys: {', '.join(section_ids)}."
    else:
        ResponseModel = ArticleSources
        section_hint = ""

    source_prompt_config = prompt_config["article_source"]
    prompt = source_prompt_config["prompt"].format(full_name=full_name, date=date, section_hint=section_hint, article_entry_text=article_entry_text)

    parsed = get_response_with_model(source_prompt_config["model"], prompt, ResponseModel, source_prompt_config["thinking_level"])    

    if section_ids:
        return ArticleSources(
            sources={
                sid: getattr(parsed.sources, f"section_{sid.replace('.', '_')}")
                for sid in section_ids
            }
        )

    return parsed

def build_source_dictionnary(article_text: str) -> dict[str, str]:
    pattern = r"Section\s+(\d+\.\d+)[\s\S]*?(<ref[^>]*>([\s\S]*?)</ref>)"

    return {
        match.group(1).strip(): match.group(2)
        for match in re.finditer(pattern, article_text)
    }

def reformat_sources(article_sources: dict[str, str], already_source: dict[str, str], match):
    raw_numbers = match.group(1)
    sections = [n.strip() for n in raw_numbers.split(",")]

    formatted_sources = []
    for section in sections:
        if section in already_source:
            formatted_sources.append(already_source[section])
            continue

        ref_num = len(already_source) + 1
        full_source = re.sub(
            r'<ref\s+name="[^"]*">',
            f'<ref name=":{ref_num}">',
            article_sources[section],
            count=1,
        )
        formatted_sources.append(full_source)
        already_source[section] = f'<ref name=":{ref_num}" />'

    return "{{,}}".join(formatted_sources)

def source_description(description: str, article_sources: dict[str, str]) -> str:
    already_source = {}

    pattern = r" \[(\d+(?:\.\d+)?(?:\s*,\s*\d+(?:\.\d+)?)*)\]"

    callback = partial(reformat_sources, article_sources, already_source)
    return re.sub(pattern, callback, description)

def replace_name(rider_info: dict, already_mentioned: set, add_wiki_links: bool, match: str) -> str:
    rider_index = match.group(2)
    is_already_mentioned = (rider_index in already_mentioned)

    if rider_index not in rider_info:
        for i in range(5):
            if f"{rider_index}-{i}" in rider_info:
                rider_index = f"{rider_index}-{i}"

    rider_info_match = rider_info[rider_index]

    if not is_already_mentioned:
        already_mentioned.add(rider_index)

    if add_wiki_links:
        if is_already_mentioned:
            return f"{rider_info_match['last_name']} ({rider_info_match['team']})"
        else:
            return f"[[{rider_info_match['full_name']}]] ({rider_info_match['team']})"
    else:
        if is_already_mentioned:
            return f"{rider_info_match['last_name']} ({rider_info_match['team']})"
        else:
            return f"{rider_info_match['full_name']} ({rider_info_match['team']})"

def add_names(year: int, text: str, add_wiki_links: bool) -> str:
    with open(RIDER_INFO_CACHE_PATH, mode='r', encoding='utf-8') as f:
        rider_info = json.load(f)

    already_mentioned = set()

    pattern = r"(`?)\breplace/([^\W\d_]+(?:-[^\W\d_]+)*)\b\1"

    callback = partial(replace_name, rider_info[str(year)], already_mentioned, add_wiki_links)
    return re.sub(pattern, callback, text) 

def add_sources_description(year: int, overwrite: bool, sources: List[str]):
    assert set(sources).issubset(SOURCES)

    description_dir = DETAILED_DESCRIPTIONS_DIR.format(year=year)
    formatted_dir = FORMATTED_DESCRIPTIONS_DIR.format(year=year)
    sourced_description_dir = SOURCED_DESCRIPTIONS_DIR.format(year=year)

    for filename in tqdm.tqdm(os.listdir(description_dir), desc=f"Adding sources to stage summaries for {year}"):
        if filename.endswith(".html"):
            stage_num = int(filename.split("_")[-1].split(".")[0])
            description_path = os.path.join(description_dir, filename)
            formatted_path = os.path.join(formatted_dir, filename)
            sourced_description_path = os.path.join(sourced_description_dir, f"stage_{stage_num}.html")

            if not overwrite and os.path.exists(sourced_description_path):
                continue

            source_dict = {}
            article_texts = get_all_articles(year, stage_num, sources)
            for article_text in article_texts.values():
                source_dict = source_dict | build_source_dictionnary(article_text)

            with open(description_path, 'r', encoding='utf-8') as f:
                description_text = f.read()

            description_with_names = add_names(year, description_text, False)
            description_with_names_links = add_names(year, description_text, True)            
            sourced_description = source_description(description_with_names_links, source_dict)

            with open(formatted_path, 'w', encoding='utf-8') as f:
                f.write(description_with_names)

            with open(sourced_description_path, 'w', encoding='utf-8') as f:
                f.write(sourced_description)

def add_names_short_summaries(year: int, overwrite: bool):
    short_summaries_dir = SHORT_SUMMARIES_DIR.format(year=year)
    formatted_short_summaries_dir = FORMATTED_SHORT_SUMMARIES_DIR.format(year=year)

    for filename in tqdm.tqdm(os.listdir(short_summaries_dir), desc=f"Adding sources to stage short summaries for {year}"):
        if filename.endswith(".html"):
            short_summary_path = os.path.join(short_summaries_dir, filename)
            formatted_short_summary_path = os.path.join(formatted_short_summaries_dir, filename)

            if not overwrite and os.path.exists(formatted_short_summary_path):
                continue

            with open(short_summary_path, 'r', encoding='utf-8') as f:
                short_summary_text = f.read()

            short_summary_with_names = add_names(year, short_summary_text, True)

            with open(formatted_short_summary_path, 'w', encoding='utf-8') as f:
                f.write(short_summary_with_names)