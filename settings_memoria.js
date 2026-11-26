// Seção "Memória e conhecimento" da tela de Configurações (central_settings.js).
// Uma linha por opção, no formato fixo. A chave, a seção e o rótulo precisam bater com
// settings_schema.py: tests/test_central_settings_web.py confere por regex. Os caminhos de lists,
// info e actions vêm de settings_memoria.py (snapshot e ACTIONS). A confirmação das ações vem do servidor.
export default {
  id: 'memoria',
  title: 'Memória e conhecimento',
  description: 'O que o assistente guarda entre uma conversa e outra, e o que ele pode pesquisar.',
  rows: [
    { key: 'memory_enabled', kind: 'bool', label: 'Memória entre sessões', keywords: ['lembrar', 'histórico', 'sessões', 'guardar'], hint: 'Guarda preferências e fatos para as próximas conversas.' },
    { key: 'autonomous_mode', kind: 'bool', label: 'Autonomia local, com limites', keywords: ['autonomia', 'pesquisa', 'pipeline', 'local', 'sozinho'], hint: 'Só no pipeline local: pesquisar na web sem pedir a cada vez.' },
    { key: 'continuity_enabled', kind: 'bool', label: 'Guardar as conversas locais neste computador (texto simples)', keywords: ['conversa', 'guardar', 'histórico', 'continuar'], hint: 'Fica só neste computador, sem criptografia. Pede confirmação ao ligar.' },
  ],
  lists: [
    { from: 'knowledge.roots', title: 'Pastas para pesquisar', keywords: ['pasta', 'conhecimento'], empty: 'Nenhuma pasta ainda.',
      itemActions: [{ action: 'remove_knowledge_root', label: 'Remover' }] },
    { from: 'search_results', title: 'Resultados da busca de teste', keywords: ['busca', 'resultado'], empty: 'Nenhum resultado ainda.' },
    { from: 'continuity.sessions', title: 'Conversas guardadas', keywords: ['conversa', 'guardada'], empty: 'Nenhuma conversa guardada.',
      itemActions: [{ action: 'continuity_restore', label: 'Usar na próxima conversa' }, { action: 'continuity_delete', label: 'Excluir' }] },
  ],
  info: [
    { from: 'knowledge.count', label: 'Trechos no índice', keywords: ['índice'] },
    { from: 'reindex.progress', label: 'Andamento da indexação', keywords: ['índice'] },
  ],
  actions: [
    { action: 'pick_knowledge_root', label: 'Adicionar pasta…', keywords: ['pasta'] },
    { action: 'reindex', label: 'Indexar agora', keywords: ['índice'] },
    { action: 'test_search', label: 'Testar busca no índice', keywords: ['busca', 'procurar'], input: { kind: 'text', label: 'Texto para buscar', placeholder: 'ex.: contrato de aluguel', maxLength: 200 } },
  ],
  blocks: [
    { group: 'night_study', title: 'Estudo noturno', collapsed: true, keywords: ['noite', 'estudo'], applyLabel: 'Aplicar',
      fields: [
        { name: 'enabled', kind: 'bool', label: 'Estudar à noite', hint: 'Estudar agora e Parar ficam no Hub.' },
        { name: 'start', kind: 'text', label: 'Começa às', maxLength: 5, hint: 'HH:MM, por exemplo 23:00.' },
        { name: 'end', kind: 'text', label: 'Termina às', maxLength: 5, hint: 'HH:MM.' },
        { name: 'max_minutes', kind: 'integer', label: 'Minutos por noite', min: 1, max: 180 },
        { name: 'max_documents', kind: 'integer', label: 'Documentos por noite', min: 1, max: 32 },
        { name: 'max_pending', kind: 'integer', label: 'Propostas pendentes, no máximo', min: 1, max: 24 },
        { name: 'max_db_mb', kind: 'integer', label: 'Tamanho do banco (MB)', min: 4, max: 128 },
        { name: 'web_enabled', kind: 'bool', label: 'Pesquisar na web', hint: 'Pede confirmação ao ligar.' },
        { name: 'web_topics', kind: 'text', label: 'Temas para pesquisar', multiline: true, maxLength: 2000, hint: 'Um por linha.' },
      ] },
  ],
};
