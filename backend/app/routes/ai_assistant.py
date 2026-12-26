from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.ai.llm_provider import AIProviderConfigurationError, AIProviderError, LLMProvider
from app.database import get_db
from app.models.analyzer_report import AnalyzerReport
from app.models.repository import Repository
from app.models.task import Task
from app.models.user import User
from app.routes.auth import get_current_user
from app.schemas.ai import ChatRequest, ChatResponse

router = APIRouter(prefix="/ai", tags=["ai"])


@router.post("/chat", response_model=ChatResponse)
async def chat(
    payload: ChatRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ChatResponse:
    provider = LLMProvider()

    context_parts: list[str] = []
    if payload.repository_id:
        repo = (
            db.query(Repository)
            .filter(Repository.id == payload.repository_id, Repository.user_id == current_user.id)
            .first()
        )
        if repo is not None:
            context_parts.append(
                f"Selected repository: {repo.full_name}\n"
                f"Description: {repo.description or 'None'}\n"
                f"Primary language: {repo.primary_language or 'Unknown'}\n"
                f"Visibility: {repo.visibility}\n"
                f"URL: {repo.repository_url or 'N/A'}"
            )
            report = (
                db.query(AnalyzerReport)
                .filter(
                    AnalyzerReport.repository_id == repo.id,
                    AnalyzerReport.user_id == current_user.id,
                    AnalyzerReport.status == "completed",
                )
                .order_by(AnalyzerReport.created_at.desc())
                .first()
            )
            if report and report.report_json:
                try:
                    parsed = json.loads(report.report_json)
                    summary_slice = {
                        "project_overview": parsed.get("project_overview"),
                        "technology_stack": parsed.get("technology_stack"),
                        "architecture": parsed.get("architecture"),
                        "dependencies": (parsed.get("dependencies") or [])[:15],
                        "next_steps": (parsed.get("next_steps") or [])[:6],
                    }
                    context_parts.append(f"Latest repository analysis report:\n{json.dumps(summary_slice, indent=2)}")
                except ValueError:
                    pass
        tasks = (
            db.query(Task)
            .filter(Task.user_id == current_user.id, Task.repository_id == payload.repository_id)
            .all()
        )
    else:
        repos = (
            db.query(Repository)
            .filter(Repository.user_id == current_user.id, Repository.selected.is_(True))
            .all()
        )
        if repos:
            repo_lines = [
                f"- {r.full_name} ({r.primary_language or 'Unknown'}): {r.description or 'No description'}"
                for r in repos
            ]
            context_parts.append("Selected repositories:\n" + "\n".join(repo_lines))
        tasks = db.query(Task).filter(Task.user_id == current_user.id).all()

    if tasks:
        task_lines = [f"- [{t.status}] ({t.priority}) {t.title}" for t in tasks[:20]]
        context_parts.append("Tracked tasks:\n" + "\n".join(task_lines))

    prompt = payload.message
    if context_parts:
        prompt = (
            "Context from the user's GitLoop workspace:\n\n"
            + "\n\n".join(context_parts)
            + f"\n\nUser question:\n{payload.message}"
        )

    try:
        reply = await provider.complete(prompt)
    except AIProviderConfigurationError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except AIProviderError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    return ChatResponse(reply=reply, conversation_id=payload.conversation_id)
