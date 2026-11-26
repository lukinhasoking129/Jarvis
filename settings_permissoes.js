// Seção "Permissões e privacidade" da tela de Configurações (central_settings.js).
// Uma linha por opção, no formato fixo. A chave, a seção e o rótulo precisam bater com
// settings_schema.py: tests/test_central_settings_web.py confere por regex.
// Só "tela" nas keywords das três opções de tela: a busca por "tela" acha exatamente essas três.
export default {
  id: 'permissoes',
  title: 'Permissões e privacidade',
  description: 'O que o assistente pode ver e fazer neste computador.',
  rows: [
    { key: 'screen_enabled', kind: 'bool', label: 'Compartilhar a tela no modo ao vivo', keywords: ['tela', 'visão', 'imagem', 'gemini', 'live', 'ao vivo'], hint: 'Imagens da tela vão para o Google só durante a conversa ao vivo.' },
    { key: 'vision_scope', kind: 'choice', label: 'Área da tela compartilhada', keywords: ['tela', 'monitor', 'janela ativa', 'visão'], hint: 'Quanto da tela entra nas imagens enviadas.' },
    { key: 'private_windows', kind: 'text', label: 'Pausar a visão quando o título da janela contiver', keywords: ['tela', 'privacidade', 'privada', 'senha', 'título', 'pausar'], hint: 'Separe os nomes por vírgula, até 500 caracteres. Ex.: Bitwarden, KeePass.' },
    { key: 'actions_enabled', kind: 'bool', label: 'Permitir controle local de aplicativos', keywords: ['controle', 'ações', 'programas', 'clicar', 'digitar', 'automação'], hint: 'Abrir programas e executar ações quando você pedir.' },
    { key: 'semantic_enabled', kind: 'bool', label: 'Reconhecer botões e campos das janelas', keywords: ['interface', 'acessibilidade', 'botões', 'campos'], hint: 'Ajuda o controle local a achar onde clicar.' },
    { key: 'confirmations_enabled', kind: 'bool', label: 'Pedir confirmação antes de mudar algo no computador', keywords: ['confirmar', 'confirmação', 'segurança', 'perguntar'], hint: 'Cada mudança pergunta antes de acontecer.' },
    { key: 'web_research_enabled', kind: 'bool', label: 'Permitir pesquisa na web até fechar o programa', keywords: ['web', 'internet', 'pesquisa', 'busca', 'navegador'], hint: 'Desliga sozinha quando o programa fecha.' },
  ],
  // Rótulos de cada valor das escolhas; a ordem aqui é a ordem da lista.
  choices: {
    vision_scope: [['main', 'Monitor principal inteiro (recomendado)'], ['active', 'Somente a janela ativa'], ['all', 'Todos os monitores']],
  },
  // Opção que só vale com outra ligada: aparece recuada e avisa quando a outra está desligada.
  depends: { vision_scope: 'screen_enabled', semantic_enabled: 'actions_enabled' },
  groups: [
    { title: 'Tela', keys: ['screen_enabled', 'vision_scope', 'private_windows'] },
    { title: 'Ações no computador', keys: ['actions_enabled', 'semantic_enabled', 'confirmations_enabled'] },
    { title: 'Internet', keys: ['web_research_enabled'] },
  ],
};
