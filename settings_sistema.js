// Seção "Sistema e diagnóstico" da tela de Configurações (central_settings.js).
// Uma linha por opção, no formato fixo. A chave, a seção e o rótulo precisam bater com
// settings_schema.py: tests/test_central_settings_web.py confere por regex.
export default {
  id: 'sistema',
  title: 'Sistema e diagnóstico',
  description: 'Como o programa inicia, fecha, avisa e fica na tela.',
  rows: [
    { key: 'startup_enabled', kind: 'bool', label: 'Iniciar junto com o Windows', keywords: ['windows', 'inicialização', 'iniciar', 'ligar o computador'], hint: 'Abre o programa quando você entra no Windows.' },
    { key: 'resident_enabled', kind: 'bool', label: 'Continuar na bandeja ao fechar a janela', keywords: ['bandeja', 'fechar', 'segundo plano', 'minimizar'], hint: 'Fechar a janela deixa o programa rodando perto do relógio.' },
    { key: 'notifications_enabled', kind: 'bool', label: 'Notificar respostas e tarefas concluídas', keywords: ['notificação', 'notificações', 'aviso', 'alerta'] },
    { key: 'panel_on_top', kind: 'bool', label: 'Manter o Painel acima das outras janelas', keywords: ['sempre visível', 'topo', 'fixar', 'alfinete', 'painel'], hint: 'Vale na janela do programa; no navegador não muda nada.' },
    { key: 'compact_on_top', kind: 'bool', label: 'Manter o Compacto acima das outras janelas', keywords: ['sempre visível', 'topo', 'fixar', 'orbe', 'compacto'], hint: 'Vale na janela do programa; no navegador não muda nada.' },
    { key: 'always_on_top', kind: 'bool', label: 'Manter a janela antiga acima das outras', keywords: ['sempre visível', 'topo', 'fixar', 'janela antiga'] },
  ],
  groups: [
    { title: 'Programa', keys: ['startup_enabled', 'resident_enabled', 'notifications_enabled'] },
    { title: 'Janelas', keys: ['panel_on_top', 'compact_on_top', 'always_on_top'] },
  ],
  // Blocos que não são opções: o botão que abre a janela antiga.
  extras: ['oldWindow'],
};
