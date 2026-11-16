"""Human-only local conversation checkpoints; no model, network or worker calls.

The App owns policy/runtime-history access. This dialog only lists bounded local
metadata and invokes its explicit host callbacks after fresh human confirmation.
Consent to persistence is not authorization for cloud migration, tool replay,
automatic restore, a provider session resume, or a network/model request.
"""
from __future__ import annotations

import threading
import tkinter as tk
from tkinter import messagebox, ttk


PRIVACY_NOTICE = (
    'Opcional e desativado por padrão. Ao habilitar, o texto da conversa pode ser '
    'gravado neste computador em texto simples, sem criptografia. Não inclua '
    'senhas ou segredos: o filtro não detecta todo dado sensível. Não são salvos '
    'áudio/imagens nem uma autorização para repetir ferramentas. Excluir remove '
    'o registro local, mas não garante apagamento seguro em disco/backups e não '
    'apaga dados de provedores. Não há migração para nuvem, fallback automático '
    'ou restauração automática. Restaurar apenas prepara o próximo histórico '
    'local, com nova política; não inicia modelo/rede nem retoma uma sessão Gemini.'
)


def _enabled(app):
    # Store instances are replaced by the host; never mutate their consent flag.
    store = getattr(app, 'continuity_store', None)
    return getattr(store, 'enabled', getattr(store, '_enabled', False)) is True


def continuity_dialog(app):
    """Open/focus one owner-thread dialog. All callbacks are bounded local host I/O.

    Required App callbacks: set_continuity_enabled(bool),
    save_conversation_checkpoint(), restore_conversation_checkpoint(session_id),
    delete_conversation_checkpoint(session_id). Restore MUST enforce fresh host
    policy/consent and may only prepare future local history, never start a model.
    The App must initialize a disabled SessionContinuityStore and must not infer
    persistence approval from opening this dialog or from restored conversation.
    """
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError('Continuidade só pode ser configurada na thread principal da UI.')
    from app_panels import _window
    from dialog_focus import activate_child
    existing = getattr(app, '_continuity_dialog', None)
    if existing is not None and existing.winfo_exists():
        activate_child(existing, app.root)
        return existing
    dialog, frame = _window(app, 'Continuidade local · consentimento humano', '880x680')
    app._continuity_dialog = dialog
    footer = dialog._jarvis_footer
    enabled = tk.BooleanVar(master=dialog, value=_enabled(app))
    state = {'busy': False, 'rows': {}, 'closed': False}
    ttk.Label(frame, text='HISTÓRICO LOCAL · OPT-IN EXPLÍCITO',
              style='Jarvis.Title.TLabel').pack(anchor='w')
    ttk.Label(frame, text=PRIVACY_NOTICE, wraplength=760, justify='left').pack(fill='x', pady=10)
    notice = ttk.Label(frame, text='', wraplength=760, justify='left')
    checkbox = ttk.Checkbutton(frame, text='Permitir persistência local da conversa (texto simples)',
                               variable=enabled)
    checkbox.pack(anchor='w', pady=8)
    notice.pack(fill='x', pady=6)
    ttk.Label(frame, text='Até 50 checkpoints · somente metadados (data UTC, provedor e rota).',
              wraplength=760).pack(anchor='w', pady=(8, 4))
    table_frame = ttk.Frame(frame)
    table_frame.pack(fill='both', expand=True)
    tree = ttk.Treeview(table_frame, columns=('date', 'provider', 'route', 'count'),
                        show='headings', height=8, selectmode='browse')
    for name, label, width in (('date', 'Atualizado (UTC)', 190), ('provider', 'Provedor', 220),
                                ('route', 'Rota', 150), ('count', 'Mensagens', 85)):
        tree.heading(name, text=label)
        tree.column(name, width=width, minwidth=60, stretch=name != 'count')
    vertical = ttk.Scrollbar(table_frame, orient='vertical', command=tree.yview)
    horizontal = ttk.Scrollbar(table_frame, orient='horizontal', command=tree.xview)
    tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
    tree.grid(row=0, column=0, sticky='nsew')
    vertical.grid(row=0, column=1, sticky='ns')
    horizontal.grid(row=1, column=0, sticky='ew')
    table_frame.columnconfigure(0, weight=1)
    table_frame.rowconfigure(0, weight=1)
    buttons = {}

    def sync_controls():
        if state['closed']:
            return
        active = _enabled(app)
        enabled.set(active)
        checkbox.configure(state='disabled' if state['busy'] else 'normal')
        buttons['save'].configure(state='normal' if active and not state['busy'] else 'disabled')
        selected = tree.selection()
        has_selection = bool(selected and selected[0] in state['rows'])
        for key in ('restore', 'delete'):
            buttons[key].configure(state='normal' if active and has_selection and not state['busy'] else 'disabled')
        buttons['refresh'].configure(state='disabled' if state['busy'] else 'normal')

    def refresh():
        tree.delete(*tree.get_children())
        state['rows'].clear()
        active = _enabled(app)
        if not active:
            notice.configure(text='Persistência desativada. Nenhum checkpoint é lido ou salvo; '
                             'desativar não exclui os checkpoints existentes.')
            sync_controls()
            return
        try:
            # The service validates/bounds each summary; never display history,
            # policy snapshots, arbitrary return reprs or conversation previews.
            summaries = app.continuity_store.list_sessions()
            for index, summary in enumerate(summaries[:50]):
                identity = summary['session_id']
                metadata = summary['metadata']
                row = f'checkpoint-{index}'
                tree.insert('', 'end', iid=row, values=(str(summary['updated_at'])[:40],
                    str(metadata['provider'])[:128], str(metadata['route'])[:128],
                    str(summary['message_count'])[:8]))
                state['rows'][row] = identity
            notice.configure(text=f'Persistência local habilitada · {len(state["rows"])} checkpoint(s). '
                             'Texto simples; restauração sempre manual e somente local.')
        except Exception:
            tree.delete(*tree.get_children())
            state['rows'].clear()
            notice.configure(text='Não foi possível listar os checkpoints locais. '
                             'Nenhum histórico foi restaurado; verifique o armazenamento local.')
        sync_controls()

    def selected_id():
        selection = tree.selection()
        return state['rows'].get(selection[0]) if selection else None

    def operation(action):
        if state['busy'] or state['closed']:
            return
        # Capture only the checked checkbox/selected immutable id before entering
        # a modal nested Tk loop; other controls cannot change an in-flight action.
        desired = enabled.get() is True if action == 'enable' else None
        identity = selected_id() if action in ('restore', 'delete') else None
        if action != 'enable' and (not _enabled(app) or (action != 'save' and identity is None)):
            sync_controls()
            return
        state['busy'] = True
        sync_controls()
        try:
            if action == 'enable':
                if desired:
                    consent = messagebox.askyesno('Habilitar conversa local em texto simples?',
                        'Autoriza gravar o texto da conversa neste computador SEM criptografia? '
                        'Pode conter dados sensíveis; não há apagamento seguro garantido em disco/backups. '
                        'Não autoriza nuvem, migração, fallback ou restauração automática.', parent=dialog)
                    if consent is not True:
                        return
                else:
                    consent = messagebox.askyesno('Desativar persistência local?',
                        'Parar novas leituras/gravações? Os checkpoints existentes não serão excluídos. '
                        'Para excluir um registro, mantenha habilitado e use Excluir.', parent=dialog)
                    if consent is not True:
                        return
                if state['closed']:
                    return
                app.set_continuity_enabled(desired)
                if not state['closed']:
                    refresh()
                return
            confirmations = {
                'save': ('Salvar checkpoint local?', 'Gravar o histórico disponível em RAM em texto simples '
                         'neste computador? Não envia para a nuvem; não garante remoção de todo dado sensível.'),
                'restore': ('Preparar histórico local?', 'Preparar este checkpoint para o PRÓXIMO histórico '
                            'local? Não inicia modelo/rede, não restaura permissões nem repete ferramentas. '
                            'Não autoriza transferência para nuvem. O host revalida a política atual.'),
                'delete': ('Excluir checkpoint local?', 'Excluir somente este registro local? Não há garantia '
                           'de apagamento seguro no disco/backups, nem exclusão nos provedores.'),
            }
            title, text = confirmations[action]
            if messagebox.askyesno(title, text, parent=dialog) is not True:
                return
            if state['closed'] or not _enabled(app):
                return
            if action == 'save':
                result = app.save_conversation_checkpoint()
            elif action == 'restore':
                result = app.restore_conversation_checkpoint(identity)
            else:
                result = app.delete_conversation_checkpoint(identity)
            if state['closed']:
                return
            refresh()
            if result is None or result is False:
                notice.configure(text='Operação não confirmada pelo host; nenhum sucesso foi presumido.')
                return
            notice.configure(text={
                'save': 'Solicitação de checkpoint local concluída. Texto simples; nenhum envio para nuvem.',
                'restore': 'Histórico preparado para uso local posterior. Nenhum modelo/rede foi iniciado.',
                'delete': 'Solicitação de exclusão local concluída; sem garantia de apagamento seguro.',
            }[action])
        except Exception:
            if not state['closed']:
                messagebox.showerror('Continuidade não concluída',
                    'A operação local não foi concluída. Nenhuma autorização para nuvem foi concedida. '
                    'Verifique o estado da sessão/política e tente novamente.', parent=dialog)
        finally:
            state['busy'] = False
            if not state['closed']:
                sync_controls()

    checkbox.configure(command=lambda: operation('enable'))
    for key, label in (('save', 'Salvar checkpoint'), ('restore', 'Preparar próximo histórico local'),
                       ('delete', 'Excluir checkpoint')):
        buttons[key] = ttk.Button(footer, text=label, command=lambda action=key: operation(action))
        buttons[key].pack(side='left', padx=(0, 8))
    buttons['refresh'] = ttk.Button(footer, text='Atualizar lista', command=refresh)
    buttons['refresh'].pack(side='left', padx=(0, 8))
    ttk.Button(footer, text='Fechar', command=dialog.destroy).pack(side='right')
    tree.bind('<<TreeviewSelect>>', lambda _event: sync_controls(), add='+')

    def release(event):
        if event.widget is dialog:
            state['closed'] = True
            if getattr(app, '_continuity_dialog', None) is dialog:
                app._continuity_dialog = None
            # No traces/timers/workers retain Tk variables after owner destruction.
    dialog.bind('<Destroy>', release, add='+')
    refresh()
    activate_child(dialog, app.root)
    return dialog
