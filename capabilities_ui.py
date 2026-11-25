"""Explicit human setup for personal connections and installed specialists."""
from __future__ import annotations
import json
import queue
import threading
import appearance
from tkinter import ttk, filedialog, messagebox, BooleanVar


def show_capabilities(app):
    from app_panels import _window
    from dialog_focus import activate_child
    existing = getattr(app, '_capabilities_dialog', None)
    if existing is not None and existing.winfo_exists():
        activate_child(existing, app.root)
        return existing
    dialog, frame = _window(app, 'Conexões e especialistas', '900x680')
    app._capabilities_dialog = dialog
    footer = dialog._jarvis_footer
    def release(event):
        if event.widget is dialog and getattr(app, '_capabilities_dialog', None) is dialog:
            app._capabilities_dialog = None
    dialog.bind('<Destroy>', release, add='+')
    ttk.Label(frame, text='CONTAS PESSOAIS · LEITURA E ESCRITA OPCIONAL',
              style='Jarvis.Title.TLabel').pack(anchor='w')
    ttk.Label(frame, text=('Google Agenda e cabeçalhos/resumos do Gmail via OAuth oficial. '
        'Você escolhe o JSON de cliente OAuth do tipo Desktop e autoriza no navegador. '
        'Tokens ficam protegidos pelo Windows DPAPI. Cada leitura exige confirmação; '
        'o resultado só entra no modelo local. Desconectar apaga o token local, não revoga '
        f'a permissão na sua conta Google. Não informe senha a {appearance.assistant_name(app)}.'),
        wraplength=720, justify='left').pack(fill='x', pady=8)
    status = ttk.Label(frame, text='', wraplength=720, justify='left')
    status.pack(fill='x', pady=6)
    operation = getattr(app, '_connector_operation', None)
    if operation is None:
        operation = {'results': queue.Queue(), 'busy': False}
        app._connector_operation = operation
    results = operation['results']
    def refresh():
        state = app.personal_connectors.status()
        if state.get('busy') or operation['busy']:
            status.configure(text='Operação Google em andamento; aguarde o consentimento/tempo limite.')
            return
        status.configure(text=('Token local: ' + ('presente (validade remota não verificada)' if state.get('connected') else 'ausente') +
            '\nOAuth disponível: ' + str(state.get('dependency_available')) +
            ' · proteção: ' + str(state.get('token_storage')) +
            '\nEscrita autorizada no token: ' + (', '.join(state.get('write_scopes', [])) or 'nenhuma')))
    calendar_write = BooleanVar(dialog, value=False)
    gmail_write = BooleanVar(dialog, value=False)
    ttk.Checkbutton(frame, text='Solicitar também criar/editar eventos (cada ação será confirmada)',
                    variable=calendar_write).pack(anchor='w', pady=2)
    ttk.Checkbutton(frame, text='Solicitar também rascunhos/enviar/arquivar/marcar lido no Gmail',
                    variable=gmail_write).pack(anchor='w', pady=2)
    def drop_vars(event):
        nonlocal calendar_write, gmail_write
        if event.widget is dialog:
            calendar_write = gmail_write = None
    dialog.bind('<Destroy>', drop_vars, add='+')
    def connect():
        if operation['busy'] or app.personal_connectors.status().get('busy'):
            return
        path = filedialog.askopenfilename(parent=dialog, title='Cliente OAuth Google Desktop',
                                          filetypes=[('JSON OAuth', '*.json')])
        if not path or operation['busy'] or app.personal_connectors.status().get('busy'): return
        writes = tuple(name for name, value in (('calendar', calendar_write.get()), ('gmail', gmail_write.get())) if value)
        permissions = ('Permissões ADICIONAIS de escrita: ' + ', '.join(writes) + '. Cada operação exige nova confirmação.'
                       if writes else 'Somente leitura; sem envio ou alteração de eventos.')
        if not messagebox.askyesno('Autorizar conta Google',
                'Abrir consentimento oficial no navegador para Agenda e Gmail? ' + permissions +
                ' O arquivo deve ser um cliente OAuth Desktop, não uma chave Vertex.', parent=dialog): return
        operation['busy'] = True
        connect_button.configure(state='disabled')
        status.configure(text='Aguardando consentimento no navegador. Não cole códigos ou senhas no chat…')
        service = app.personal_connectors
        def work():
            try:
                if writes:
                    service.connect(path, write_scopes=list(writes))
                else:
                    service.connect(path)
                results.put((True, 'Conta autorizada. Cada leitura e alteração continua exigindo confirmação.'))
            except Exception as exc:
                results.put((False, str(exc)))
        threading.Thread(target=work, daemon=True, name='jarvis-google-consent').start()
    def disconnect():
        if operation['busy']: return
        if messagebox.askyesno('Desconectar', 'Apagar o token local? A autorização remota deve ser revogada na sua conta Google.', parent=dialog):
            operation['busy'] = True
            connect_button.configure(state='disabled')
            service = app.personal_connectors
            def work():
                try:
                    service.disconnect()
                    results.put((True, 'Token local removido. Revogue a permissão remota na sua conta Google, se desejar.'))
                except Exception as exc:
                    results.put((False, str(exc)))
            threading.Thread(target=work, daemon=True, name='jarvis-google-disconnect').start()
    connect_button = ttk.Button(frame, text='Autorizar Google…', command=connect)
    connect_button.pack(anchor='w', pady=4)
    if operation['busy']:
        connect_button.configure(state='disabled')
    ttk.Button(frame, text='Desconectar token local', command=disconnect).pack(anchor='w', pady=4)
    ttk.Label(frame, text='Redes sociais: sem conectores de leitura autenticados nesta versão. '
        'Abrir o site não equivale a integração. APIs oficiais exigem registro/permissões '
        'por plataforma; não há scraping de sessões ou senhas.', wraplength=720,
        justify='left').pack(fill='x', pady=12)
    ttk.Separator(frame).pack(fill='x', pady=10)
    ttk.Label(frame, text='ESPECIALISTAS LOCAIS · CAPACIDADES VERIFICÁVEIS',
              style='Jarvis.Title.TLabel').pack(anchor='w')
    agents = app.creative_tasks.list_agents()
    agents += app.specialist_agents.agents() if hasattr(app, 'specialist_agents') else []
    def describe(item):
        if not isinstance(item, dict):
            return '• ' + str(item)[:80]
        state = item.get('availability', item.get('installed', ''))
        return '• ' + ' · '.join(str(part)[:60] for part in (
            item.get('id', '?'), item.get('capability', ''), item.get('model', ''), state) if part not in ('', None))
    ttk.Label(frame, text='\n'.join(describe(item) for item in agents),
              wraplength=720, justify='left').pack(fill='x', pady=8)
    ttk.Button(frame, text='Delegar tarefa a um especialista…',
               command=app.configure_specialists).pack(anchor='w', pady=4)
    ttk.Label(frame, text=('Blender: cenas por primitivas/materiais/câmera, .blend e prévia opcional. '
        'FFmpeg: corte/concatenação de vídeo, sem áudio. A seleção é por capacidade instalada, '
        'não um ranking universal de agentes IA. scene_plan/video_plan/text_review são papéis do MESMO '
        'qwen2.5:7b local: criam rascunhos e não executam a entrega. Não baixa programas nem executa código arbitrário. '
        'Você pode delegar tarefas direto pelo botão acima; o modelo também pode pedir pelo pipeline local, sempre com sua confirmação.'),
        wraplength=720, justify='left').pack(fill='x', pady=8)
    receipts = ttk.Label(frame, text='', wraplength=720, justify='left')
    receipts.pack(fill='x', pady=8)
    def poll():
        if not dialog.winfo_exists(): return
        try:
            while True:
                ok, text = results.get_nowait()
                operation['busy'] = False
                connect_button.configure(state='normal')
                refresh()
                messagebox.showinfo('Conexão Google' if ok else 'Conexão não concluída', text, parent=dialog)
        except queue.Empty: pass
        notices = getattr(app, 'completion_notices', None)
        if notices:
            receipts.configure(text='\n'.join(item['title'] for item in notices.snapshot()[:10]) or 'Nenhuma conclusão nesta execução.')
        dialog._jarvis_after(250, poll)
    refresh()
    dialog._jarvis_after(250, poll)
    ttk.Button(footer, text='Fechar', command=dialog.destroy).pack(side='right')
    activate_child(dialog, app.root)
    return dialog
