import base64
import os
import time as time_sleep
from typing import Optional, Type
from google import genai
from google.genai import types, interactions
from pydantic import BaseModel

API_KEY = os.getenv("GOOGLE_AI_WIKI_KEY")
client = genai.Client(api_key=API_KEY)

GEMINI_THINKING_LEVELS = {
    "low": types.ThinkingLevel.LOW,
    "medium": types.ThinkingLevel.MEDIUM,
    "high": types.ThinkingLevel.HIGH,
}


def get_response_with_model(
    reference_model: str,
    prompt: str,
    response_model: Optional[Type[BaseModel]] = None,
    thinking_level: str = "low",
    image_bytes: Optional[bytes] = None,
    mime_type: str = "image/jpeg",
    media_resolution: str = "ultra-high",
) -> BaseModel | str:
    reference_config = interactions.GenerationConfig(thinking_level=thinking_level)

    inputs = []
    if image_bytes is not None:
        b64_data = base64.b64encode(image_bytes).decode("utf-8")
        inputs.append(
            {
                "type": "image",
                "data": b64_data,
                "mime_type": mime_type,
                "media_resolution": media_resolution,
            }
        )
    inputs.append({"type": "text", "text": prompt})

    kwargs = {
        "model": reference_model,
        "generation_config": reference_config,
        "input": inputs,
        "cache_control": interactions.RequestCacheControl(mode="off"),
    }
    if response_model is not None:
        kwargs["response_format"] = {
            "type": "text",
            "mime_type": "application/json",
            "schema": response_model.model_json_schema(),
        }

    interaction = client.interactions.create(**kwargs)

    if response_model is not None:
        return response_model.model_validate_json(interaction.output_text)
    return interaction.output_text


def create_inlined_request(
    prompt: str,
    year: Optional[int] = None,
    stage: Optional[int] = None,
    thinking_level: str = "low",
    image_bytes: Optional[bytes] = None,
    mime_type: str = "image/jpeg",
    media_resolution: types.PartMediaResolutionLevel = types.PartMediaResolutionLevel.MEDIA_RESOLUTION_ULTRA_HIGH,
    metadata: Optional[dict[str, str]] = None,
) -> types.InlinedRequest:
    config = types.GenerateContentConfig(
        thinking_config=types.ThinkingConfig(
            thinking_level=GEMINI_THINKING_LEVELS[thinking_level],
        )
    )

    contents = []
    if image_bytes is not None:
        contents.append(
            types.Part.from_bytes(
                data=image_bytes,
                mime_type=mime_type,
                media_resolution=media_resolution,
            )
        )
    contents.append(prompt)

    request_metadata = metadata if metadata is not None else {"year": str(year), "stage": str(stage)}

    return types.InlinedRequest(
        contents=contents,
        config=config,
        metadata=request_metadata,
    )


def gemini_batch_request(
    requests: list[types.InlinedRequest],
    model: str,
    request_name: str,
) -> list[types.InlinedResponse]:
    batch_job = client.batches.create(
        model=model,
        src=requests,
        config={"display_name": request_name},
    )

    print(f"Batch job created: {batch_job.name} (State: {batch_job.state})")

    # Poll until completed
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

    raise RuntimeError(f"Job failed with error: {batch_job.error}")
