import os
import time as time_sleep
from google import genai
from google.genai import types, interactions
from pydantic import BaseModel

API_KEY = os.getenv("GOOGLE_AI_WIKI_KEY")
client = genai.Client(api_key=API_KEY)

GEMINI_THINKING_LEVELS = {
    "low": types.ThinkingLevel.LOW,
    "medium": types.ThinkingLevel.MEDIUM,
    "high": types.ThinkingLevel.HIGH
}


def get_response_with_model(reference_model: str, prompt: str, response_model: BaseModel, thinking_level: str = "low") -> BaseModel:
    reference_config = interactions.GenerationConfig(thinking_level=thinking_level)
    
    interaction = client.interactions.create(
            model=reference_model,
            generation_config=reference_config,
            input=[
                {"type": "text", 
                "text": prompt}
            ],
            response_format={
                "type": "text",
                "mime_type": "application/json",
                "schema": response_model.model_json_schema()
            },
        )

    return response_model.model_validate_json(interaction.output_text)

def create_inlined_request(prompt: str, year: int, stage: int, thinking_level: str="low") -> types.InlinedRequest:
    SUMMARY_CONFIG = types.GenerateContentConfig(
        thinking_config=types.ThinkingConfig(
            thinking_level=GEMINI_THINKING_LEVELS[thinking_level],
        ),
    )
    
    return types.InlinedRequest(
                contents=[prompt],
                config=SUMMARY_CONFIG,
                metadata={"year": str(year), "stage": str(stage)}
            )

def gemini_batch_request(requests: list[types.InlinedRequest], model: str, request_name: str) -> list[types.InlinedResponse]:
    client = genai.Client(api_key=API_KEY)

    batch_job = client.batches.create(
        model=model,
        src=requests,
        config={"display_name": request_name}
    )

    print(f"Batch job created: {batch_job.name} (State: {batch_job.state})")

    # 4. Poll until completed
    while batch_job.state not in (
        types.JobState.JOB_STATE_SUCCEEDED,
        types.JobState.JOB_STATE_FAILED,
        types.JobState.JOB_STATE_CANCELLED,
    ):
        print(f"Current state: {batch_job.state}... waiting 60s")
        time_sleep.sleep(60)
        batch_job = client.batches.get(name=batch_job.name)

    if batch_job.state == types.JobState.JOB_STATE_SUCCEEDED:
        return batch_job.dest.inlined_responses

    else:
        raise(f"Job failed with error: {batch_job.error}")