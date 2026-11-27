"""Nome do assistente em execução: perfil, título da janela e avisos de status.

Sem Tk: recebe o app por parâmetro (ou um objeto parecido, como SimpleNamespace nos testes).
"""
from __future__ import annotations

import appearance
from personality import ProfileError

APP_VERSION = "0.15.2"
VOICE_SESSION_WARNING = ("A conversa por voz em andamento continua com o nome anterior. "
                         "O nome novo vale na próxima.")


def window_title(name: str, version: str = APP_VERSION) -> str:
    return f"{name} • {version}"


def user_label(user_name: str) -> str:
    """Rótulo de quem fala quando o usuário é o interlocutor; sem nome cadastrado vira 'Você'."""
    return appearance.clean_user_name(user_name) or "Você"


def voice_session_active(app) -> bool:
    """Conversa por voz em andamento: a ao vivo (live_active) ou o pipeline local (_pipeline_running)."""
    return bool(getattr(app, "live_active", False) or getattr(app, "_pipeline_running", False))


def sync_profile_name(app, name: str) -> bool:
    """Grava o nome no perfil. Se não der para gravar, mantém em memória e avisa. True se gravou."""
    profile = app.profile if isinstance(app.profile, dict) else {}
    if profile.get("nome") == name:
        return True
    try:
        app.profile = app.profile_store.save({**profile, "nome": name})
        return True
    except (ProfileError, OSError, ValueError) as exc:
        if isinstance(app.profile, dict):
            app.profile["nome"] = name
        app.status.set("Nome aplicado nesta sessão, mas o perfil não pôde ser salvo: " + str(exc))
        return False


def wake_train_text(name: str) -> str:
    return f"Gravar palavra de ativação (“{name}”)"


def refresh_visible(app, name: str) -> None:
    """Leva o nome aos textos Tk já abertos: título da janela, dica da bandeja e botão de gravar."""
    root = getattr(app, "root", None)
    if root is not None:
        root.title(window_title(name))
    set_tray_name = getattr(getattr(app, "tray", None), "set_name", None)
    if callable(set_tray_name):
        set_tray_name(name)
    button = getattr(app, "_wake_train_button", None)
    if button is not None:
        try:
            button.configure(text=wake_train_text(name))
        except Exception:
            # Diálogo já fechado: o widget foi destruído. Não pode impedir o aviso de status.
            pass
    set_startup_name = getattr(getattr(app, "startup", None), "set_name", None)
    if callable(set_startup_name):
        try:
            set_startup_name(name)
        except Exception:
            # Falha de disco na pasta de inicialização não pode impedir o resto da troca de nome.
            pass
    set_shortcuts_name = getattr(getattr(app, "shortcuts", None), "set_name", None)
    if callable(set_shortcuts_name):
        try:
            set_shortcuts_name(name)
        except OSError:
            # Atalho alheio ou pasta bloqueada não pode impedir o resto da troca de nome.
            pass


def _profile_name(app) -> str:
    profile = getattr(app, "profile", None)
    if isinstance(profile, dict):
        return appearance.clean_name(profile.get("nome"))
    return appearance.DEFAULT["name"]


def apply_to_app(app, data) -> None:
    """Leva um nome novo ao app em execução. Chamado por App.apply_appearance."""
    name = appearance.clean_name(data.get("name") if isinstance(data, dict) else None)
    # App.__init__ guarda o nome da aparência em _applied_assistant_name; o perfil não serve
    # de referência porque o painel de personalidade já o trocou antes de chegar aqui.
    last = getattr(app, "_applied_assistant_name", None) or _profile_name(app)
    if name == last:
        return
    app._applied_assistant_name = name
    saved = sync_profile_name(app, name)
    refresh_visible(app, name)
    if not saved:
        return  # o aviso de perfil não salvo já está na barra de status
    if voice_session_active(app):
        app.status.set(VOICE_SESSION_WARNING)
    else:
        app.status.set(f"Nome do assistente: {name}.")


def follow_profile_name(app, previous_name) -> None:
    """Chamado pelo painel de personalidade depois de salvar o perfil.

    Só sincroniza nomes que já são válidos para a aparência (2 a 24 caracteres, sem símbolos
    estranhos). Um nome fora disso fica só no perfil: não é cortado nem regravado.
    """
    profile = getattr(app, "profile", None)
    if not isinstance(profile, dict):
        return
    novo = profile.get("nome")
    if not isinstance(novo, str) or novo == previous_name:
        return
    if appearance.clean_name(novo, "") != novo or novo == appearance.assistant_name(app):
        return
    appearance.apply(app, {"name": novo})
