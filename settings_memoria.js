// Seção "Memória e conhecimento" da tela de Configurações (central_settings.js).
// Nesta fase só os liga/desliga; pastas, estudo noturno e continuidade vêm depois.
// Uma linha por opção, no formato fixo. A chave, a seção e o rótulo precisam bater com
// settings_schema.py: tests/test_central_settings_web.py confere por regex.
export default {
  id: 'memoria',
  title: 'Memória e conhecimento',
  description: 'O que o assistente guarda entre uma conversa e outra.',
  rows: [
    { key: 'memory_enabled', kind: 'bool', label: 'Memória entre sessões', keywords: ['lembrar', 'histórico', 'sessões', 'guardar'], hint: 'Guarda preferências e fatos para as próximas conversas.' },
    { key: 'autonomous_mode', kind: 'bool', label: 'Autonomia local, com limites', keywords: ['autonomia', 'pesquisa', 'pipeline', 'local', 'sozinho'], hint: 'Só no pipeline local: pesquisar na web sem pedir a cada vez.' },
  ],
  // Parte que ainda fica na janela antiga nesta fase.
  pending: 'Pastas de conhecimento, estudo noturno e a conversa guardada ainda ficam na janela antiga.',
};
