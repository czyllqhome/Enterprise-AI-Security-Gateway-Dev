from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from ..core.config import get_settings
from ..models.chat_session import ChatSession
from ..schemas.messages import MessageResponse
from ..schemas.sessions import SessionDetail
from .chat_context import active_history, attachment_context, recent_messages
from .provider_credential_service import ProviderCredentialService, UnsupportedProviderError


class SessionNotFoundError(Exception):
    pass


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
        normalized_title = (title or "").strip() or self._generate_default_title(normalized_username)
        session = ChatSession(
            title=normalized_title,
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
            title=session.title,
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

    def _generate_default_title(self, username: str) -> str:
        normalized_username = username.strip() or "Guest"
        session_count = self.db.scalar(
            select(func.count(ChatSession.id)).where(ChatSession.created_by == normalized_username),
        ) or 0
        return f"{normalized_username} · Chat {int(session_count) + 1}"
