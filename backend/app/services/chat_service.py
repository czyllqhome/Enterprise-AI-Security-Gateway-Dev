from datetime import UTC, datetime, timedelta, timezone
import json
import logging
import re
import time
from typing import Any
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..models.chat_message import ChatMessage
from ..models.uploaded_file import UploadedFile
from ..models.user import User
from ..models.provider_credential import ProviderCredential
from ..models.attachment import ChatSendSnapshot, MessageAttachment
from ..core.auth import is_admin
from ..core.config import get_settings
from ..core.scan_proof import ScanProofError, canonical_json_digest, create_scan_proof, decode_scan_proof
from ..schemas.guardrail import GuardrailEntity
from ..schemas.rule_policy import MODERATION_RULES_VERSION
from ..schemas.messages import (
    AssistantReplyResponse, BusinessSensitiveFinding, ChatConfirmRequest, ChatPreviewRequest, ChatPreviewResponse,
)
from .guardrails.business_sensitive_scanner import BusinessSensitiveCategory, BusinessSensitiveResult
from .guardrails.llm_guard_service import GuardrailUnavailableError, get_guardrail_service
from .llm.openai_client import LLMProviderError
from .llm.provider_factory import get_llm_client
from .log_service import LogService
from .provider_credential_service import ProviderCredentialNotFoundError
from .scan_event_service import ScanEventService
from .session_service import SessionNotFoundError, SessionService
from .chat_context import SYSTEM_PLACEHOLDER_INSTRUCTION, active_history, attachment_context, recent_messages
from .system_setting_service import SystemSettingService
from .attachment_access_service import AttachmentAccessService, AttachmentAccessError
from .attachment_integrity import sha256


logger = logging.getLogger(__name__)


class GuardrailViolationError(Exception):
    pass


class ScanConfirmationError(GuardrailViolationError):
    pass


class PromptScanError(RuntimeError):
    pass


class ChatService:
    def __init__(self, db: Session):
        self.db = db
        self.settings = get_settings()
        self.session_service = SessionService(db)
        self.guardrail_service = get_guardrail_service()
        self.log_service = LogService(db)
        self.scan_event_service = ScanEventService(db)
        self.setting_service = SystemSettingService(db)

    def _should_block_scan(self, scan) -> bool:
        return bool(
            scan.bancode_triggered
            or scan.prompt_injection_triggered
            or scan.ban_topics_triggered
            or (
                scan.business_sensitive_result.contains_business_sensitive
                and scan.business_sensitive_result.risk_level == "high"
            )
        )

    def _log_detected_types(self, scan, *, attachment_requires_confirmation: bool) -> list[str]:
        detected_types = list(scan.entity_types or [])
        if scan.bancode_triggered:
            detected_types.append("SOURCE_CODE_ATTEMPT")
        if scan.prompt_injection_triggered:
            detected_types.append("PROMPT_INJECTION_ATTEMPT")
        if scan.ban_topics_triggered:
            detected_types.extend(
                f"BAN_TOPIC:{topic}" for topic in (scan.banned_topics or ["restricted-topic"])
            )
        if scan.business_sensitive_result.contains_business_sensitive:
            detected_types.extend(
                [
                    f"BUSINESS_SENSITIVE:{category.name}"
                    for category in scan.business_sensitive_result.categories
                ]
                or ["BUSINESS_SENSITIVE"]
            )
        if attachment_requires_confirmation:
            detected_types.append("BUSINESS_SENSITIVE_ATTACHMENT")
        return list(dict.fromkeys(detected_types))

    def preview_message(
        self, payload: ChatPreviewRequest, username: str, *, hide_engine_details: bool = False,
    ) -> ChatPreviewResponse:
        session = self.session_service.get_session(payload.session_id, username=username)
        session_id, session_provider, session_model = session.id, session.provider, session.model
        enabled_scanners = self.setting_service.get_enabled_scanners()
        strict_mode = self.setting_service.get_scanner_strict_mode()
        pii_config = self.setting_service.get_pii_config()
        user_id = self.db.scalar(select(User.id).where(User.username == username))
        rule_policy = self.setting_service.get_rule_policy(user_id)
        message = payload.message.strip()
        if not message:
            raise GuardrailViolationError("A user prompt is required.")
        attachments = self._read_attachments(payload.attachment_file_id, username, reviewable=True)
        attachment_bindings = self._attachment_bindings(payload.attachment_file_id, username)
        attachment_finding = self._attachment_business_finding(payload.attachment_file_id, username)
        llm_messages, history_entities = self._build_llm_context(session.id, username)
        llm_messages.append({"role": "user", "content": message, **({"attachments": attachments} if attachments else {})})
        # Reserve references in the active context, including assistant turns
        # whose original user message may already be outside the token budget.
        reserved = {entity["replacement"] for entity in history_entities}
        for item in llm_messages:
            if item["role"] != "system":
                reserved.update(re.findall(r"\[REDACTED_[A-Z0-9_]+_\d+\]", item["content"]))
        get_llm_client(session.provider, db=self.db).validate_attachments(llm_messages, session.model)
        business_runtime = None
        business_runtime_unavailable = False
        if "business_sensitive" in enabled_scanners:
            try:
                business_runtime = self.guardrail_service.resolve_business_sensitive_runtime(self.db)
            except Exception:
                business_runtime_unavailable = True
        scanner_config_hash = self.guardrail_service.get_config_fingerprint(
            enabled_scanners,
            pii_config=pii_config,
            rule_policy=rule_policy,
            business_runtime=business_runtime,
            business_runtime_unavailable=business_runtime_unavailable,
            strict_mode=strict_mode,
        )
        self.db.commit()
        started = time.perf_counter()
        try:
            scan = self.guardrail_service.scan_text(
                message,
                reserved_placeholders=reserved,
                pii_config=pii_config,
                rule_policy=rule_policy,
                enabled_scanners=enabled_scanners,
                business_runtime=business_runtime,
                business_runtime_unavailable=business_runtime_unavailable,
                strict_mode=strict_mode,
            )
        except Exception as exc:
            # A failed scan has no trustworthy sanitized text or findings. Commit
            # both audit rows before propagating the original HTTP error.
            failure = exc if isinstance(exc, GuardrailUnavailableError) else None
            try:
                self.log_service.create_scan_failure(
                    session_id=session_id, username=username, provider=session_provider, model=session_model,
                    duration_ms=round((time.perf_counter() - started) * 1000, 3),
                    degraded_scanners=failure.degraded_scanners if failure else [],
                    scanner_timings=failure.scanner_timings if failure else {},
                )
                self.db.commit()
            except Exception:
                self.db.rollback()
                logger.error("Could not persist the failed prompt scan audit.")
            if failure:
                raise
            # Scanner exceptions may echo the prompt. Keep existing response
            # codes without passing their messages to the client or ASGI log.
            safe_detail = "安全检测未完成，已阻止发送。请稍后重试。"
            if isinstance(exc, (GuardrailViolationError, LLMProviderError, ProviderCredentialNotFoundError, ValueError)):
                raise GuardrailViolationError(safe_detail) from None
            if isinstance(exc, SessionNotFoundError):
                raise SessionNotFoundError(safe_detail) from None
            raise PromptScanError(safe_detail) from None
        findings = ([BusinessSensitiveFinding(source="prompt", result=scan.business_sensitive_result)]
                    if scan.business_sensitive_result.contains_business_sensitive else [])
        if attachment_finding is not None:
            findings.append(attachment_finding)
        attachment_requires_confirmation = any(
            finding.source == "attachment" and finding.result.contains_business_sensitive
            for finding in findings
        )
        status = (
            "blocked"
            if self._should_block_scan(scan)
            else "needs_confirmation"
            if scan.has_sensitive_data
            or scan.business_sensitive_result.contains_business_sensitive
            or attachment_requires_confirmation
            else "clean"
        )
        event = self.scan_event_service.create_preview_event(
            session_id=session_id,
            username=username,
            provider=session_provider,
            model=session_model,
            status=status,
            blocked_reason=scan.blocked_reason,
            scan=scan,
        )
        self.log_service.create_log(
            session_id=session.id,
            message_id=None,
            scan_event_id=event.id,
            username=username,
            decision={"clean": "allowed", "needs_confirmation": "review", "blocked": "blocked"}[status],
            sanitized_content=scan.sanitized_text,
            detected_entity_types=self._log_detected_types(
                scan,
                attachment_requires_confirmation=attachment_requires_confirmation,
            ),
        )
        # Keep the audit event intact. Confirmations must use exactly the entity
        # mapping sent to the client, including its displayed source labels.
        preview_entities = scan.entities
        if hide_engine_details:
            preview_entities = [
                entity.model_copy(update={"source": "pii", "sources": []}) for entity in scan.entities
            ]
        input_digest = self._scan_payload_digest(
            original_message=scan.original_text,
            sanitized_message=scan.sanitized_text,
            detected_entities=preview_entities,
            attachment_file_id=payload.attachment_file_id,
            enabled_scanners=scan.enabled_scanners,
            attachment_bindings=attachment_bindings,
        )
        event.input_digest = input_digest
        event.scanner_config_hash = scanner_config_hash
        scan_proof, proof_expires_at = create_scan_proof(
            event_id=event.id,
            session_id=session_id,
            username=username,
            payload_digest=input_digest,
            scanner_config_hash=scanner_config_hash,
            attachment_file_id=payload.attachment_file_id,
        )
        event.proof_expires_at = datetime.fromtimestamp(proof_expires_at, UTC)
        snapshot = None
        if status != "blocked":
            snapshot = ChatSendSnapshot(
                id=str(uuid4()), user_id=user_id, session_id=session_id, scan_event_id=event.id,
                provider=session_provider, model=session_model, policy_hash=self._send_policy_hash(session_id, user_id),
                prompt_hash=sha256(message.encode()), sanitized_prompt=scan.sanitized_text,
                attachments_json=attachment_bindings,
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=15), state="ready",
            )
            self.db.add(snapshot)
        self.db.commit()
        return ChatPreviewResponse(
            snapshot_id=snapshot.id if snapshot else None,
            scan_event_id=event.id,
            session_id=session_id,
            attachment_file_id=payload.attachment_file_id,
            status=status,
            blocked_reason=scan.blocked_reason,
            original_message=scan.original_text,
            sanitized_message=scan.sanitized_text,
            detected_entities=preview_entities,
            has_sensitive_data=scan.has_sensitive_data,
            llm_guard_hit_count=scan.llm_guard_hit_count,
            secrets_hit_count=scan.secrets_hit_count,
            privacy_filter_hit_count=scan.privacy_filter_hit_count,
            pii_hit_count=scan.pii_hit_count,
            presidio_hit_count=scan.presidio_hit_count,
            pii_engine=scan.pii_engine,
            custom_regex_hit_count=scan.custom_regex_hit_count,
            scanners=scan.scanners,
            enabled_scanners=scan.enabled_scanners,
            entity_types=scan.entity_types,
            business_sensitive_result=scan.business_sensitive_result,
            business_sensitive_findings=findings,
            scan_proof=scan_proof if status != "blocked" else None,
            proof_expires_at=event.proof_expires_at if status != "blocked" else None,
            degraded_scanners=scan.degraded_scanners,
            scan_duration_ms=scan.scan_duration_ms,
        )

    def confirm_message(self, payload: ChatConfirmRequest, username: str) -> AssistantReplyResponse:
        prepared = self._prepare_confirmation(payload, username=username)
        if prepared.get("completed_response") is not None:
            return prepared["completed_response"]
        try:
            assistant_reply = prepared["llm_client"].chat(prepared["llm_messages"], prepared["session_model"])
        except Exception as exc:
            self._mark_confirmation_failed(prepared["event_id"], prepared["snapshot_id"], exc)
            raise
        return self._complete_confirmation(prepared, assistant_reply=assistant_reply, username=username)

    def confirm_message_stream(self, payload: ChatConfirmRequest, username: str):
        prepared = self._prepare_confirmation(payload, username=username)

        def generate():
            if prepared.get("completed_response") is not None:
                yield {"event": "completed", "response": prepared["completed_response"].model_dump(mode="json")}
                return
            yield {"event": "accepted", "scan_event_id": prepared["event_id"]}
            chunks: list[str] = []
            try:
                for delta in prepared["llm_client"].stream_chat(prepared["llm_messages"], prepared["session_model"]):
                    if delta:
                        chunks.append(delta)
                        yield {"event": "delta", "text": delta}
                assistant_reply = "".join(chunks).strip()
                if not assistant_reply:
                    raise LLMProviderError("Model stream did not contain text output.")
                response = self._complete_confirmation(prepared, assistant_reply=assistant_reply, username=username)
                yield {"event": "completed", "response": response.model_dump(mode="json")}
            except GeneratorExit:
                self._mark_confirmation_failed(
                    prepared["event_id"], prepared["snapshot_id"], RuntimeError("Client cancelled stream."),
                )
                raise
            except Exception as exc:
                self._mark_confirmation_failed(prepared["event_id"], prepared["snapshot_id"], exc)
                yield {"event": "error", "detail": str(exc), "retryable": True}
        return generate()

    def _prepare_confirmation(self, payload: ChatConfirmRequest, *, username: str) -> dict[str, Any]:
        session = self.session_service.get_session(payload.session_id, username=username)
        self.db.refresh(session, with_for_update=True)
        user = self.db.scalar(select(User).where(User.username == username))
        snapshot = self.db.get(ChatSendSnapshot, payload.snapshot_id) if payload.snapshot_id else None
        if snapshot is None or snapshot.user_id != user.id or snapshot.session_id != session.id:
            raise ScanConfirmationError("A valid server preview is required before sending.")
        if snapshot.state == "completed":
            return {"completed_response": AssistantReplyResponse(
                attachment_context=attachment_context(self.db, self._active_history(session.id)),
                session_id=session.id,
                session_title=self.session_service.display_title(session),
                session_title_pending=bool(session.title_pending),
                user_message=self.db.get(ChatMessage, snapshot.user_message_id),
                assistant_message=self.db.get(ChatMessage, snapshot.assistant_message_id),
            )}
        if snapshot.state != "ready":
            raise ScanConfirmationError("This send is already running or has an uncertain result; do not resend.")
        expires = snapshot.expires_at.replace(tzinfo=UTC) if snapshot.expires_at.tzinfo is None else snapshot.expires_at
        if (expires <= datetime.now(UTC) or snapshot.provider != session.provider
                or snapshot.model != session.model or snapshot.policy_hash != self._send_policy_hash(session.id, user.id)):
            raise ScanConfirmationError("Preview expired or configuration/history changed; preview again.")
        original_message = payload.original_message.strip()
        if (sha256(original_message.encode()) != snapshot.prompt_hash
                or payload.sanitized_message != snapshot.sanitized_prompt):
            raise ScanConfirmationError("Message differs from the approved preview.")
        expected_ids = [entry["file_id"] for entry in snapshot.attachments_json]
        if expected_ids != ([payload.attachment_file_id] if payload.attachment_file_id is not None else []):
            raise ScanConfirmationError("Attachment differs from the approved preview.")
        attachments = self._read_attachments(payload.attachment_file_id, username, reviewable=True)
        attachment_bindings = self._attachment_bindings(payload.attachment_file_id, username)
        if attachment_bindings != snapshot.attachments_json:
            raise ScanConfirmationError("Original file changed; preview again.")

        enabled_scanners = self.setting_service.get_enabled_scanners()
        strict_mode = self.setting_service.get_scanner_strict_mode()
        event = self._validate_confirmation(
            payload,
            snapshot=snapshot,
            username=username,
            original_message=original_message,
            enabled_scanners=enabled_scanners,
            strict_mode=strict_mode,
            attachment_bindings=attachment_bindings,
        )
        sanitized_message = event.sanitized_input
        llm_messages, session_entities = self._build_llm_context(session.id, username)
        if {e["replacement"] for e in session_entities}.intersection(
            e.replacement for e in payload.detected_entities
        ):
            raise ScanConfirmationError("A placeholder is already in use. Please preview the message again.")
        llm_messages.append({
            "role": "user",
            "content": sanitized_message,
            **({"attachments": attachments} if attachments else {}),
        })
        client = get_llm_client(session.provider, db=self.db)
        client.validate_attachments(llm_messages, session.model)
        claimed = self.db.execute(update(ChatSendSnapshot).where(
            ChatSendSnapshot.id == snapshot.id,
            ChatSendSnapshot.state == "ready",
        ).values(state="running")).rowcount
        if claimed != 1:
            self.db.rollback()
            raise ScanConfirmationError("This preview has already been consumed.")
        self.scan_event_service.claim_for_confirmation(event)
        self.session_service.set_first_title(
            session, sanitized_message,
            business_sensitive=bool((event.business_sensitive_result_json or {}).get("contains_business_sensitive")),
        )
        user_message = ChatMessage(
            session_id=session.id,
            role="user",
            original_content=original_message,
            sanitized_content=sanitized_message,
            used_content=sanitized_message,
            has_sensitive_data=event.has_sensitive_data,
            sensitive_entities_json=[entity.model_dump() for entity in payload.detected_entities] or None,
        )
        self.db.add(user_message)
        self.db.flush()
        for attachment in attachments:
            self.db.add(MessageAttachment(
                message_id=user_message.id,
                file_id=attachment.file_id,
                sha256=attachment.sha256,
                filename=attachment.filename,
            ))
        snapshot.user_message_id = user_message.id
        self.log_service.attach_message(scan_event_id=event.id, message_id=user_message.id)
        session_entities.extend(entity.model_dump() for entity in payload.detected_entities)
        self.db.commit()
        return {
            "event_id": event.id,
            "snapshot_id": snapshot.id,
            "session_id": session.id,
            "session_model": session.model,
            "user_message_id": user_message.id,
            "llm_messages": llm_messages,
            "session_entities": session_entities,
            "llm_client": client,
        }

    def _mark_confirmation_failed(self, event_id: int, snapshot_id: str, exc: Exception) -> None:
        event = self.scan_event_service.get_event(event_id)
        if event is not None:
            self.scan_event_service.mark_send_failed(event, str(exc))
        snapshot = self.db.get(ChatSendSnapshot, snapshot_id)
        if snapshot is not None and snapshot.state == "running":
            snapshot.state = "unknown"
        self.db.commit()

    def _complete_confirmation(self, prepared: dict[str, Any], *, assistant_reply: str, username: str) -> AssistantReplyResponse:
        deanonymized_reply = self.guardrail_service.deanonymize_text(
            assistant_reply,
            prepared["session_entities"],
        )
        assistant_message = ChatMessage(
            session_id=prepared["session_id"],
            role="assistant",
            original_content=assistant_reply,
            sanitized_content=deanonymized_reply,
            used_content=assistant_reply,
            has_sensitive_data=False,
            sensitive_entities_json=None,
        )
        self.db.add(assistant_message)
        self.db.flush()
        user_message = self.db.get(ChatMessage, prepared["user_message_id"])
        snapshot = self.db.get(ChatSendSnapshot, prepared["snapshot_id"])
        snapshot.assistant_message_id = assistant_message.id
        snapshot.state = "completed"
        event = self.scan_event_service.get_event(prepared["event_id"])
        if event is None:
            raise ScanConfirmationError("Scan event disappeared before confirmation completed.")
        self.scan_event_service.mark_confirmed(
            event,
            assistant_raw_output=assistant_reply,
            assistant_display_output=deanonymized_reply,
        )
        event.username = username
        session = self.session_service.get_session(prepared["session_id"], username=username)
        session.updated_at = datetime.now(UTC)
        self.db.commit()
        self.db.refresh(user_message)
        self.db.refresh(assistant_message)
        self.db.refresh(session)

        return AssistantReplyResponse(
            attachment_context=attachment_context(self.db, self._active_history(session.id)),
            session_id=session.id,
            session_title=self.session_service.display_title(session),
            session_title_pending=bool(session.title_pending),
            user_message=user_message,
            assistant_message=assistant_message,
        )

    def _validate_confirmation(
        self,
        payload: ChatConfirmRequest,
        *,
        snapshot: ChatSendSnapshot,
        username: str,
        original_message: str,
        enabled_scanners: list[str],
        strict_mode: bool,
        attachment_bindings: list[dict],
    ):
        if payload.scan_event_id is None or not payload.scan_proof:
            raise ScanConfirmationError("A valid scan proof is required. Please scan the message again.")
        event = self.scan_event_service.get_event_for_confirmation(
            payload.scan_event_id,
            session_id=payload.session_id,
            username=username,
            lock=True,
        )
        if event is None or event.id != snapshot.scan_event_id:
            raise ScanConfirmationError("Scan event was not found for this user, session, and snapshot.")
        if event.status not in {"clean", "needs_confirmation"} or event.consumed_at is not None:
            raise ScanConfirmationError("Scan event has already been consumed or cannot be confirmed.")
        scanner_config_hash = self.guardrail_service.get_config_fingerprint(
            enabled_scanners,
            db=self.db,
            rule_policy=self.setting_service.get_rule_policy(snapshot.user_id),
            strict_mode=strict_mode,
        )
        input_digest = self._scan_payload_digest(
            original_message=original_message,
            sanitized_message=payload.sanitized_message,
            detected_entities=payload.detected_entities,
            attachment_file_id=payload.attachment_file_id,
            enabled_scanners=enabled_scanners,
            attachment_bindings=attachment_bindings,
        )
        try:
            claims = decode_scan_proof(payload.scan_proof)
        except ScanProofError as exc:
            raise ScanConfirmationError(str(exc)) from exc
        expected = {
            "event_id": payload.scan_event_id,
            "session_id": payload.session_id,
            "username": username,
            "payload_digest": input_digest,
            "scanner_config_hash": scanner_config_hash,
            "attachment_file_id": payload.attachment_file_id,
        }
        if any(claims.get(key) != value for key, value in expected.items()):
            raise ScanConfirmationError("Scan proof does not match the approved message. Please scan again.")
        if event.input_digest != input_digest or event.scanner_config_hash != scanner_config_hash:
            raise ScanConfirmationError("Scanner configuration or message content changed. Please scan again.")
        if payload.sanitized_message != event.sanitized_input:
            raise ScanConfirmationError("Sanitized message does not match the approved guardrail output.")
        if event.has_sensitive_data != bool(payload.detected_entities):
            raise ScanConfirmationError("Detected entity mapping does not match the approved scan.")
        if not event.has_sensitive_data and payload.sanitized_message != original_message:
            raise ScanConfirmationError("A clean message must be sent without modification.")
        return event

    def _scan_payload_digest(
        self,
        *,
        original_message: str,
        sanitized_message: str,
        detected_entities: list[GuardrailEntity],
        attachment_file_id: int | None,
        enabled_scanners: list[str],
        attachment_bindings: list[dict] | None = None,
    ) -> str:
        return canonical_json_digest({
            "original_message": original_message,
            "sanitized_message": sanitized_message,
            "detected_entities": [entity.model_dump(mode="json") for entity in detected_entities],
            "attachment_file_id": attachment_file_id,
            "enabled_scanners": enabled_scanners,
            "attachment_bindings": attachment_bindings or [],
        })

    def _read_attachments(self, file_id: int | None, username: str, *, reviewable: bool = False):
        if file_id is None:
            return []
        try:
            service = AttachmentAccessService(self.db)
            reader = service.read_reviewable if reviewable else service.read_approved
            return [reader(file_id, username)]
        except AttachmentAccessError as exc:
            raise GuardrailViolationError(str(exc)) from exc

    def _attachment_bindings(self, file_id: int | None, username: str) -> list[dict]:
        if file_id is None:
            return []
        try:
            return [AttachmentAccessService(self.db).review_binding(file_id, username)]
        except AttachmentAccessError as exc:
            raise GuardrailViolationError(str(exc)) from exc

    def _attachment_business_finding(self, file_id: int | None, username: str) -> BusinessSensitiveFinding | None:
        if file_id is None:
            return None
        record = self._get_accessible_attachment(file_id, username=username)
        payload = self._load_json_payload(record.review_result_json) or {}
        if not payload.get("contains_business_sensitive"):
            return None
        categories = []
        for hit in payload.get("hits") or []:
            try:
                categories.append(BusinessSensitiveCategory(
                    name=hit.get("category"), matched_text=hit.get("matched_text", ""), reason=hit.get("reason", ""),
                ))
            except Exception:
                continue
        result = BusinessSensitiveResult(
            contains_business_sensitive=True,
            risk_level=payload.get("risk_level", "medium"),
            categories=categories,
            summary=payload.get("summary", "检测到商务敏感内容。"),
            confidence=payload.get("confidence", 0.0),
        )
        return BusinessSensitiveFinding(
            source="attachment", file_id=record.id, filename=record.original_filename, result=result,
        )

    def _send_policy_hash(self, session_id: int, user_id: int) -> str:
        history = self.db.scalars(select(ChatMessage).where(ChatMessage.session_id == session_id)
                                  .order_by(ChatMessage.id)).all()
        data = {
            "settings": get_settings().model_dump(mode="json"),
            "scanners": self.setting_service.get_enabled_scanners(),
            "pii": self.setting_service.get_pii_config().model_dump(),
            "rule_policy": self.setting_service.get_rule_policy(user_id).model_dump(),
            "moderation_rules_version": MODERATION_RULES_VERSION,
            "history": [(m.id, m.used_content) for m in history],
            "endpoints": [(p.provider, p.base_url, p.api_key, p.updated_at)
                          for p in self.db.scalars(select(ProviderCredential).order_by(ProviderCredential.id))],
        }
        return sha256(json.dumps(data, sort_keys=True, default=str).encode())

    def _get_accessible_attachment(self, file_id: int, *, username: str) -> UploadedFile:
        user = self.db.scalar(select(User).where(User.username == username))
        record = self.db.scalar(select(UploadedFile).where(UploadedFile.id == file_id))
        if record is None or (record.uploaded_by != username and (user is None or not is_admin(user))):
            raise GuardrailViolationError(f"Attachment {file_id} was not found.")
        return record

    def _load_json_payload(self, payload: Any) -> Any:
        if not isinstance(payload, str):
            return payload
        try:
            return json.loads(payload)
        except json.JSONDecodeError:
            return None

    def _active_history(self, session_id: int) -> list[ChatMessage]:
        settings = getattr(self, "settings", get_settings())
        return active_history(recent_messages(self.db, session_id, settings.chat_context_max_messages), settings)

    def _build_llm_context(self, session_id: int, username: str | None = None) -> tuple[list[dict], list[dict]]:
        if username is None:
            username = self.session_service.get_session(session_id).created_by
        messages = self._active_history(session_id)
        prepared = [{"role": "system", "content": SYSTEM_PLACEHOLDER_INSTRUCTION}]
        entities: list[dict] = []
        seen_placeholders: set[str] = set()
        for message in messages:
            item = {"role": message.role, "content": message.used_content or ""}
            attachments = []
            for reference in message.attachments:
                try:
                    attachments.append(AttachmentAccessService(self.db).read_confirmed(
                        reference.file_id, username, reference.sha256,
                    ))
                except AttachmentAccessError as exc:
                    raise GuardrailViolationError(str(exc)) from exc
            if attachments:
                item["attachments"] = attachments
            if item["content"] or attachments:
                prepared.append(item)
            if message.role == "user":
                for entity in message.sensitive_entities_json or []:
                    replacement = entity.get("replacement")
                    if replacement and replacement not in seen_placeholders:
                        seen_placeholders.add(replacement)
                        entities.append(entity)
        return prepared, entities

    def _deanonymize_assistant_reply(self, session_id: int, assistant_reply: str) -> str:
        session_entities = self._collect_session_entities(session_id)
        return self.guardrail_service.deanonymize_text(assistant_reply, session_entities)

    def _collect_session_entities(self, session_id: int) -> list[dict]:
        stmt = (
            select(ChatMessage)
            .where(ChatMessage.session_id == session_id, ChatMessage.role == "user")
            .order_by(ChatMessage.created_at, ChatMessage.id)
        )
        messages = self.db.scalars(stmt).all()
        entities: list[dict] = []
        seen_placeholders: set[str] = set()

        for message in messages:
            for entity in message.sensitive_entities_json or []:
                replacement = entity.get("replacement")
                if not replacement or replacement in seen_placeholders:
                    continue
                seen_placeholders.add(replacement)
                entities.append(entity)

        return entities
