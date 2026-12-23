import re

from sqlalchemy import desc, func, select, update
from sqlalchemy.orm import Session

from ..core.config import get_settings
from ..models.chat_log import ChatLog
from ..models.chat_message import ChatMessage
from ..models.chat_session import ChatSession
from ..schemas.messages import MessageResponse
from ..schemas.sessions import SessionDetail
from .chat_context import active_history, attachment_context, recent_messages
from .provider_credential_service import ProviderCredentialService, UnsupportedProviderError
from .session_title import BUSINESS_TITLE, DEFAULT_TITLE, fallback_title, question_text, summarize_question


class SessionNotFoundError(Exception):
    pass


def _legacy_title(session: ChatSession) -> bool:
    return session.title_pending is None and (
        session.title == "New Chat"
        or bool(re.fullmatch(re.escape(session.created_by) + r" · Chat \d+", session.title))
    )


class SessionService:
    def __init__(self, db: Session):
        self.db = db
        self.settings = get_settings()
        self.provider_service = ProviderCredentialService(db)

    def create_session(
        self,
        title: str | None = None,
        username: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        *,
        use_demo_default: bool = False,
    ) -> ChatSession:
        provider_name = (provider or "").strip().lower() or self.settings.default_provider
        if use_demo_default:
            selected_model = self.provider_service.demo_default_model(provider_name)
        else:
            provider_details = self.provider_service.get_provider(provider_name)
            selected_model = (model or "").strip() or provider_details.default_model
            if provider_details.is_custom and selected_model not in provider_details.models:
                raise UnsupportedProviderError("该模型不在平台的可用模型列表中。")
        normalized_username = (username or "").strip() or "Guest"
        normalized_title = (title or "").strip()
        session = ChatSession(
            title=normalized_title or DEFAULT_TITLE,
            title_pending=not normalized_title,
            created_by=normalized_username,
            provider=provider_name,
            model=selected_model,
        )
        self.db.add(session)
        self.db.commit()
        self.db.refresh(session)
        return session

    def list_sessions(self, username: str | None = None) -> list[ChatSession]:
        stmt = select(ChatSession).order_by(desc(ChatSession.updated_at), desc(ChatSession.id))
        if username is not None:
            stmt = stmt.where(ChatSession.created_by == username)
        stmt = stmt.limit(max(self.settings.session_list_limit, 1))
        return list(self.db.scalars(stmt).all())

    def get_session(self, session_id: int, username: str | None = None) -> ChatSession:
        stmt = select(ChatSession).where(ChatSession.id == session_id)
        if username is not None:
            stmt = stmt.where(ChatSession.created_by == username)
        session = self.db.scalar(stmt)
        if session is None:
            raise SessionNotFoundError(f"Session {session_id} was not found.")
        return session

    def get_session_detail(self, session_id: int, username: str | None = None) -> SessionDetail:
        session = self.get_session(session_id, username=username)
        display_limit = max(self.settings.session_detail_message_limit, 1)
        newest_messages = recent_messages(self.db, session_id, max(display_limit, self.settings.chat_context_max_messages))
        return SessionDetail(
            id=session.id,
            title=self.display_title(session),
            created_by=session.created_by,
            provider=session.provider,
            model=session.model,
            created_at=session.created_at,
            updated_at=session.updated_at,
            messages=[MessageResponse.model_validate(item) for item in reversed(newest_messages[:display_limit])],
            attachment_context=attachment_context(self.db, active_history(newest_messages, self.settings)),
        )

    def delete_session(self, session_id: int, username: str | None = None) -> None:
        session = self.get_session(session_id, username=username)
        self.db.delete(session)
        self.db.commit()

    def update_session_settings(
        self, session_id: int, provider: str, model: str, username: str | None = None,
        *, use_demo_default: bool = False,
    ) -> ChatSession:
        session = self.get_session(session_id, username=username)
        provider_name = provider.strip().lower()
        if use_demo_default:
            normalized_model = self.provider_service.demo_default_model(provider_name)
        else:
            provider_details = self.provider_service.get_provider(provider_name)
            allowed_models = provider_details.models or [provider_details.default_model]
            normalized_model = model.strip()
            if normalized_model not in allowed_models:
                normalized_model = provider_details.default_model

        session.provider = provider_name
        session.model = normalized_model
        self.db.commit()
        self.db.refresh(session)
        return session

    def display_titles(self, sessions: list[ChatSession]) -> dict[int, str]:
        """Read legacy defaults in one batch without rewriting chat history."""
        legacy = {item.id for item in sessions if _legacy_title(item)}
        titles = {item.id: DEFAULT_TITLE if item.id in legacy else item.title for item in sessions}
        if legacy:
            first_ids = select(func.min(ChatMessage.id)).where(
                ChatMessage.session_id.in_(legacy), ChatMessage.role == "user",
            ).group_by(ChatMessage.session_id)
            rows = self.db.execute(
                select(ChatMessage.session_id, func.substr(ChatMessage.sanitized_content, 1, 512),
                       ChatLog.detected_entity_types)
                .outerjoin(ChatLog, ChatLog.message_id == ChatMessage.id)
                .where(ChatMessage.id.in_(first_ids))
            )
            for session_id, text, types in rows:
                sensitive = any(kind.startswith("BUSINESS_SENSITIVE") for kind in types or [])
                titles[session_id] = BUSINESS_TITLE if sensitive else fallback_title(question_text(text))
        return titles

    def display_title(self, session: ChatSession) -> str:
        return self.display_titles([session])[session.id]

    def set_first_title(self, session: ChatSession, sanitized: str, *, business_sensitive: bool) -> None:
        """Called under the confirmation's session lock before inserting the user message."""
        if not session.title_pending and not _legacy_title(session):
            return
        if self.db.scalar(select(ChatMessage.id).where(
            ChatMessage.session_id == session.id, ChatMessage.role == "user",
        ).limit(1)) is not None:
            return
        question = "" if business_sensitive else question_text(sanitized)
        session.title = BUSINESS_TITLE if business_sensitive else fallback_title(question)
        session.title_pending = bool(question and self.settings.session_title_model.strip())

    def summarize_title(self, session_id: int, username: str) -> str:
        session = self.get_session(session_id, username=username)
        if not session.title_pending:
            return self.display_title(session)
        question = question_text(self.db.scalar(
            select(func.substr(ChatMessage.sanitized_content, 1, 512)).where(
                ChatMessage.session_id == session_id, ChatMessage.role == "user",
            ).order_by(ChatMessage.id).limit(1)
        ))
        fallback = session.title
        if not question or fallback != fallback_title(question):
            return fallback
        # Claim once and release the database connection before model inference.
        # Metadata writes must not reorder the user's recent conversations.
        target = update(ChatSession).where(
            ChatSession.id == session_id, ChatSession.created_by == username, ChatSession.title == fallback,
        ).values(updated_at=ChatSession.updated_at)
        claimed = self.db.execute(target.where(ChatSession.title_pending.is_(True)).values(title_pending=False))
        self.db.commit()
        if claimed.rowcount == 1:
            title = summarize_question(question, self.settings)
            if title:
                self.db.execute(target.values(title=title))
                self.db.commit()
        return self.get_session(session_id, username=username).title
