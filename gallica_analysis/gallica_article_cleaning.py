import os
import re
import tqdm
import json
import yaml
from typesafe_sdk import TypeSafeClient, Noul

from gallica_analysis.gallica_article_parsing import SOURCES
from gallica_analysis.gallica_article_sources import get_source_article, build_full_source

OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY")
OPENROUTER_BASE_URL = "https://openrouter.ai/api"

ark_ids_cache_paths = 'gallica_analysis/cache/ark_ids/{journal}_ark_ids.json'
article_paths = 'gallica_analysis/analysis_outputs/full_articles/{journal}/{year}/'
clean_article_paths = 'gallica_analysis/analysis_outputs/clean_articles/{journal}/{year}/'

with open('gallica_analysis/journal_metadata.json', 'r', encoding='utf-8') as f:
    journal_metadata = json.load(f)

def clean_article(article_text: str, year: int, date: str, source: str) -> str:
    assert source in SOURCES
    full_name = journal_metadata["journal"][source]["full_name"]
    source_index = journal_metadata["journal"][source]["section_index"]

    client = TypeSafeClient(
        api_key=OPENROUTER_API_KEY,
        base_url=OPENROUTER_BASE_URL
    )

    ark_ids_cache_path = ark_ids_cache_paths.format(journal=source)

    with open(ark_ids_cache_path, 'r', encoding='utf-8') as f:
        ark_id_cache = json.load(f)
        article_ark_id = ark_id_cache[date]

    cleaned_article = ""
    page_counter = 0
    source_counter = 0
    expected_sections = []
    for i, split in enumerate(article_text.split("-----")):
        if "--- Page " in split:
            page_counter += 1

        response = client.system_one(
            state={'document': split},
            questions={
                "cleaned_article": Noul(instructions=f"This is a part of the {full_name} Journal from {str(year)}, is this article or snippet related to reporting on the Tour de France Cycling race ?")
            }
        )

        if response.answers['cleaned_article'].noul >= 0.5:
            source_counter += 1
            section_id = f"{source_index}.{i + 1}"
            expected_sections.append(section_id)
            cleaned_article +=\
            f"\n\nSection {section_id} : " +\
            f"\n\nSource : {f'wiki_source_{page_counter}_{i+1}_{source_counter}'}" +\
            split +\
            "-----"

    if not expected_sections:
        return cleaned_article

    sources = get_source_article(cleaned_article, date, source, section_ids=expected_sections)

    regex_pattern = r"wiki_source_(\d+)_(\d+)_(\d+)"
    str_matches = re.findall(regex_pattern, cleaned_article)

    for page_num, section_num, ref_num in str_matches:
        cleaned_article = cleaned_article.replace(
            f"wiki_source_{page_num}_{section_num}_{ref_num}", 
            build_full_source(sources.sources[f'{source_index}.{int(section_num)}'], int(page_num), int(ref_num), article_ark_id, date, source))

    return cleaned_article

def clean_tdf_articles(year: int, overwrite: bool, source: str):
    assert source in SOURCES
    
    article_dir = article_paths.format(journal=source, year=year)
    clean_article_dir = clean_article_paths.format(journal=source, year=year)

    for filename in tqdm.tqdm(os.listdir(article_dir), desc=f"Processing articles for {year}"):
        if filename.endswith(".txt"):
            date = filename.split('_')[0]
            stage_num = filename.split('_')[-1].split('.')[0]

            article_path = os.path.join(article_dir, filename)
            clean_article_path = os.path.join(clean_article_dir, f"stage_{stage_num}.txt")

            if not overwrite and os.path.exists(clean_article_path):
                continue

            with open(article_path, 'r', encoding='utf-8') as f:
                article_text = f.read()

            cleaned_text = clean_article(article_text, year, date, source)

            with open(clean_article_path, 'w', encoding='utf-8') as f:
                f.write(cleaned_text)

def clean_tdf_journals(year: int, overwrite: bool, sources: dict[str, str]):
    assert set(sources).issubset(SOURCES)

    for source in sources:
        clean_tdf_articles(year, overwrite, source)