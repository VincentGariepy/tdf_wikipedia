import os
import re
import tqdm
import json
import yaml
from google.genai import types

from gallica_analysis.gallica_article_parsing import SOURCES
from utils.gemini_utils import create_inlined_request, gemini_batch_request

with open("gallica_analysis/analysis_promtps.yaml", "r") as file:
    prompt_config = yaml.safe_load(file)

article_paths = 'gallica_analysis/analysis_outputs/full_articles/{journal}/{year}/'
clean_article_paths = 'gallica_analysis/analysis_outputs/clean_articles/{journal}/{year}/'
detailed_description_paths = 'gallica_analysis/analysis_outputs/descriptions/detailed_descriptions/{year}/'

with open('gallica_analysis/journal_metadata.json', 'r', encoding='utf-8') as f:
    journal_metadata = json.load(f)

def create_stage_summary_request(year: int, stage_num: int, article_texts: dict[str, str]) ->  list[types.InlinedRequest]:
    available_sections = {}
    articles_text = ""
    for source in article_texts.keys():
        article_text = article_texts[source]
        available_sections[source] = sorted(
            set(re.findall(r"(?m)^Section\s+(\d+\.\d+)\s*:", article_text)),
            key=lambda s: tuple(map(int, s.split("."))),
        )
        source_full_name = journal_metadata['journal'][source]['full_name']
        articles_text += f"{source_full_name} : \n\n\n {re.sub(r"^Source\s*:.*(?:\r?\n)?", "", article_text, flags=re.MULTILINE)}"
        articles_text += "\n\n=================\n"

    description_config = prompt_config.stage_description
    prompt = description_config.prompt.format(year=year, 
                                              stage_num=stage_num, 
                                              description_example=prompt_config.descripton_example, 
                                              available_sections=str(available_sections), 
                                              articles_text=articles_text)

    return create_inlined_request(prompt, year, stage_num, description_config.thinking_level)


def process_batch_requests(responses: list[types.InlinedResponse], year: int, overwrite: bool):
    for item in responses:
        stage = int(item.metadata.get("stage"))
        assert (1 <= stage <= 21)

        try:
            stage_summary = item.response.text
        except Exception:
            print(f"Could not parse TDF {str(year)}, stage {str(stage)}")
            print(item)

        detailed_description_path = os.path.join(detailed_description_paths.format(year=year), f"stage_{stage}.html")

        if not overwrite and os.path.exists(detailed_description_path):
            continue

        with open(detailed_description_path, 'w', encoding='utf-8') as f:
            f.write(stage_summary)

def get_all_articles(year: int, stage: int, sources: list[str]) -> dict[str, str]:
    articles = {}
    for source in sources:
        article_path = f"{clean_article_paths.format(journal=source, year=year)}/stage_{stage}.txt"
        if not os.path.exists(article_path):
            article_path = f"{clean_article_paths.format(journal=source, year=year)}/stage_{stage+1}.txt"
            if not os.path.exists(article_path):
                continue

        with open(article_path, "r", encoding="utf-8") as f:
            articles[source] = f.read()
    return articles

def create_stage_summaries_for_year(year: int, overwrite: bool, sources: list[str], stages: int = 21, test: bool=False):
    assert set(sources).issubset(SOURCES)
    if test:
        stages = 2

    summary_requests = []
    for stage in tqdm.tqdm(range(1,stages+1), desc=f"Creating stage summaries for {year}"):
        article_texts = get_all_articles(year, stage, sources)

        detailed_description_path = os.path.join(detailed_description_paths.format(year=year), f"stage_{stage}.html")

        if not overwrite and os.path.exists(detailed_description_path):
            continue

        summary_requests.append(create_stage_summary_request(year, stage, article_texts))

    if not summary_requests:
        return
    
    summary_responses = gemini_batch_request(summary_requests, 
                                             prompt_config.stage_description.model, 
                                             f"{str(year)}-TDF-summary-batch")
    
    process_batch_requests(summary_responses, year, overwrite)
