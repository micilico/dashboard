from __future__ import annotations

import posixpath
import shutil

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from common import error_detail
from common.performance import JobQueueFull, SSE_HEADERS, format_sse

from .. import config
from ..security import resolve_path_within, validate_public_id
from ..services.downloads import ACTIVE_STATUSES, DownloadRegistry, get_registry
from ..services.gofile import RcloneError, RcloneRemote, _safe_relative, _refresh_remote_paths
from .csrf_guard import require_action_guard
from .jobs import _build_factory

router = APIRouter()


def _registry(request: Request) -> DownloadRegistry:
    return getattr(request.app.state, "download_registry", None) or get_registry()


def _check_live_rate(request: Request) -> None:
    limiter = getattr(request.app.state, "live_limiter", None)
    if limiter is not None and not limiter.allow(
        request.client.host if request.client else "unknown"
    ):
        raise HTTPException(
            status_code=429,
            detail=error_detail("rate_limited", "Trop d’actualisations en peu de temps.", "Réessayer"),
        )


def _download_id(download_id: str) -> str:
    try:
        return validate_public_id(download_id, "identifiant de téléchargement")
    except ValueError:
        raise HTTPException(
            status_code=422,
            detail=error_detail(
                "invalid_download_id",
                "Identifiant de téléchargement invalide.",
                "Recharger la page",
            ),
        ) from None


def _require_download(registry: DownloadRegistry, download_id: str) -> dict:
    record = registry.get(download_id)
    if record is None:
        raise HTTPException(
            status_code=404,
            detail=error_detail(
                "download_not_found",
                "Téléchargement introuvable.",
                "Recharger la liste des téléchargements",
            ),
        )
    return record


def _parts_relative(download_id: str) -> str:
    root = _safe_relative(config.GOFILE_PARTS_PATH, fallback="gofile/.partial")
    return posixpath.join(root, download_id)


def _purge_download_artifacts(record: dict, *, include_staging: bool) -> None:
    download_id = str(record["id"])
    staging_path = str(record.get("stagingPath") or "")
    if config.GOFILE_UPLOAD_MODE == "rclone":
        try:
            uploader = RcloneRemote()
        except RcloneError:
            uploader = None
        if uploader is not None:
            uploader.purge_quietly(_parts_relative(download_id))
            if include_staging and staging_path:
                uploader.purge_quietly(staging_path)
                parent = posixpath.dirname(staging_path)
                _refresh_remote_paths([parent] if parent else [])
        return
    if include_staging and staging_path:
        try:
            absolute = resolve_path_within(
                config.MOUNT_PATH,
                staging_path,
                must_exist=False,
            )
        except ValueError:
            return
        shutil.rmtree(absolute, ignore_errors=True)


@router.get("/downloads")
async def list_downloads(request: Request):
    _check_live_rate(request)
    return _registry(request).snapshot()


@router.get("/downloads/events")
async def download_events(request: Request):
    _check_live_rate(request)
    registry = _registry(request)
    hub = request.app.state.section_hub
    try:
        hub.snapshot("downloads")
    except KeyError:
        hub.register(
            "downloads",
            lambda: registry.snapshot(),
            interval=0.5,
            fingerprint_factory=lambda: registry.fingerprint(),
        )

    async def frames():
        async for frame in hub.stream(["downloads"]):
            yield format_sse(frame)

    return StreamingResponse(frames(), media_type="text/event-stream", headers=SSE_HEADERS)


@router.post("/downloads/{download_id}/pause", dependencies=[Depends(require_action_guard)])
async def pause_download(request: Request, download_id: str):
    valid = _download_id(download_id)
    registry = _registry(request)
    record = _require_download(registry, valid)
    if record["status"] not in ACTIVE_STATUSES:
        raise HTTPException(
            status_code=409,
            detail=error_detail(
                "download_not_active",
                "Ce téléchargement n’est pas en cours.",
                "Actualiser la liste des téléchargements",
            ),
        )
    updated = registry.request_pause(valid)
    return {"download": updated}


@router.post("/downloads/{download_id}/resume", status_code=202, dependencies=[Depends(require_action_guard)])
async def resume_download(
    request: Request,
    download_id: str,
    payload: dict | None = Body(default=None),
):
    valid = _download_id(download_id)
    registry = _registry(request)
    record = _require_download(registry, valid)
    if record["status"] in ACTIVE_STATUSES:
        raise HTTPException(
            status_code=409,
            detail=error_detail(
                "download_active",
                "Ce téléchargement est déjà en cours.",
                "Attendre la fin ou l’annuler",
            ),
        )
    if not record.get("resumable") or record["status"] not in {
        "paused",
        "failed",
        "interrupted",
        "cancelled",
    }:
        raise HTTPException(
            status_code=409,
            detail=error_detail(
                "download_not_resumable",
                "Ce téléchargement ne peut pas être repris.",
                "Relancer un nouvel import Gofile",
            ),
        )
    password = ""
    if isinstance(payload, dict):
        raw_password = payload.get("password")
        if raw_password is not None:
            if not isinstance(raw_password, str) or len(raw_password) > 512:
                raise HTTPException(
                    status_code=422,
                    detail=error_detail(
                        "gofile_invalid_url",
                        "Mot de passe Gofile invalide.",
                        "Vérifier le mot de passe du lien",
                    ),
                )
            password = raw_password
    if record.get("hasPassword") and not password:
        raise HTTPException(
            status_code=422,
            detail=error_detail(
                "gofile_password_required",
                "Ce lien Gofile est protégé par un mot de passe.",
                "Saisir le mot de passe du lien",
            ),
        )
    previous_status = record["status"]
    registry.clear_controls(valid)
    registry.update(
        valid,
        status="queued",
        phase="resolving",
        speed=0,
        averageSpeed=0,
        etaSeconds=None,
        error=None,
        message="Reprise en attente…",
        finishedAt=None,
        startedAt=None,
        outcome="",
        reason="",
        persist=True,
    )
    if record.get("provider") == "http":
        internal = registry.get_internal(valid) or {}
        target_url = str(internal.get("_url") or "")
        if not target_url:
            raise HTTPException(
                status_code=409,
                detail=error_detail(
                    "download_not_resumable",
                    "L’URL de ce téléchargement direct n’est plus disponible.",
                    "Relancer un nouvel import avec le lien",
                ),
            )
        try:
            factory = _build_factory(
                "direct_import",
                {"url": target_url},
                registry=registry,
                download_id=valid,
            )
        except HTTPException:
            registry.update(valid, status=previous_status, persist=True)
            raise
    else:
        url = f"https://gofile.io/d/{record['contentId']}"
        factory = _build_factory(
            "gofile_import",
            {"url": url, "password": password},
            registry=registry,
            download_id=valid,
        )
    manager = request.app.state.job_manager
    try:
        job = await manager.submit_thread(
            f"cloud:gofile_import:download:{valid}",
            factory,
            metadata={"kind": "gofile_import", "downloadId": valid},
        )
    except JobQueueFull:
        registry.update(
            valid,
            status=previous_status,
            message="Trop de traitements en attente.",
            error={
                "code": "job_queue_full",
                "message": "Trop de traitements en attente.",
                "recovery": "Attendre la fin d’une tâche puis réessayer",
            },
            persist=True,
        )
        raise HTTPException(
            status_code=429,
            detail=error_detail(
                "job_queue_full",
                "Trop de traitements en attente.",
                "Attendre la fin d’une tâche puis réessayer",
            ),
        )
    registry.update(valid, jobId=str(job.get("id") or ""), persist=False)
    return {"download": registry.get(valid), "job": job}


@router.post("/downloads/{download_id}/cancel", dependencies=[Depends(require_action_guard)])
async def cancel_download(request: Request, download_id: str):
    valid = _download_id(download_id)
    registry = _registry(request)
    record = _require_download(registry, valid)
    status = record["status"]
    if status == "cancelled":
        return {"download": record}
    if status in ACTIVE_STATUSES:
        registry.request_cancel(valid)
        if status == "queued":
            job_id = str(record.get("jobId") or "")
            if job_id:
                try:
                    await request.app.state.job_manager.cancel(job_id)
                except Exception:
                    pass
            registry.mark_cancelled(valid)
            registry.clear_controls(valid)
        return {"download": registry.get(valid)}
    if status in {"paused", "failed", "interrupted"}:
        await run_in_threadpool(
            _purge_download_artifacts,
            record,
            include_staging=True,
        )
        registry.mark_cancelled(valid)
        registry.clear_controls(valid)
        return {"download": registry.get(valid)}
    raise HTTPException(
        status_code=409,
        detail=error_detail(
            "download_not_cancellable",
            "Ce téléchargement ne peut plus être annulé.",
            "Actualiser la liste des téléchargements",
        ),
    )


@router.post("/downloads/{download_id}/remove", dependencies=[Depends(require_action_guard)])
async def remove_download(request: Request, download_id: str):
    valid = _download_id(download_id)
    registry = _registry(request)
    record = _require_download(registry, valid)
    if record["status"] in ACTIVE_STATUSES:
        raise HTTPException(
            status_code=409,
            detail=error_detail(
                "download_active",
                "Annuler d’abord le téléchargement en cours.",
                "Mettre en pause ou annuler le téléchargement",
            ),
        )
    await run_in_threadpool(_purge_download_artifacts, record, include_staging=False)
    removed = registry.remove(valid)
    return {"removed": bool(removed), "id": valid}
