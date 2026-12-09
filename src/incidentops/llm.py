from typing import TypeVar
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_groq import ChatGroq
from pydantic import BaseModel
from incidentops.config import settings

SchemaT = TypeVar("SchemaT", bound=BaseModel)


def get_llm() -> ChatGroq | None:
    if not settings.groq_api_key or settings.groq_api_key.startswith("your_"):
        return None
    return ChatGroq(
        api_key=settings.groq_api_key,
        model=settings.llm_model,
        temperature=0.1,
    )


async def invoke_structured(
    schema: type[SchemaT],
    system_prompt: str,
    user_prompt: str,
    fallback_factory: callable,
) -> SchemaT:
    llm = get_llm()
    if llm is None:
        return fallback_factory()
    try:
        structured_llm = llm.with_structured_output(schema)
        result = await structured_llm.ainvoke(
            [SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)]
        )
        if isinstance(result, schema):
            return result
        return schema.model_validate(result)
    except Exception:
        return fallback_factory()


async def invoke_text(
    system_prompt: str,
    user_prompt: str,
    fallback_text: str,
) -> str:
    llm = get_llm()
    if llm is None:
        return fallback_text
    try:
        resp = await llm.ainvoke(
            [SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)]
        )
        content = getattr(resp, "content", "")
        return content.strip() if isinstance(content, str) and content.strip() else fallback_text
    except Exception:
        return fallback_text