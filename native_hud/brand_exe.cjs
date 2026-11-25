// Grava o nome do assistente nos metadados (FileDescription e ProductName) de uma cópia do electron.exe.
// Uso: <electron como node> brand_exe.cjs <origem> <destino> <nome>
// Sai com 0 em sucesso, 2 se faltar argumento ou o nome vier vazio, e 1 em qualquer outro erro.
const fs = require('fs');
const path = require('path');

const origem = process.argv[2];
const destino = process.argv[3];
const nome = (process.argv[4] || '').trim();

if (!origem || !destino || !nome) {
  console.error('uso: brand_exe.cjs <origem> <destino> <nome>');
  process.exit(2);
}

try {
  // O resedit fica na pasta electron_build; achá-lo por aqui evita depender do diretório atual.
  const ResEdit = require(require.resolve('resedit', {
    paths: [path.join(__dirname, '..', 'electron_build')],
  }));

  const exe = ResEdit.NtExecutable.from(fs.readFileSync(origem), { ignoreCert: true });
  const res = ResEdit.NtExecutableResource.from(exe);
  const infos = ResEdit.Resource.VersionInfo.fromEntries(res.entries);
  if (!infos.length) {
    throw new Error('o executável de origem não tem VERSIONINFO');
  }

  // Grava o nome em todos os idiomas do VERSIONINFO, para o Windows mostrar o mesmo em qualquer um.
  const vi = infos[0];
  for (const lang of vi.getAllLanguagesForStringValues()) {
    vi.setStringValues(lang, { FileDescription: nome, ProductName: nome });
  }
  vi.outputToResourceEntries(res.entries);
  res.outputResource(exe);

  fs.writeFileSync(destino, Buffer.from(exe.generate()));
} catch (erro) {
  console.error(erro && erro.message ? erro.message : String(erro));
  process.exit(1);
}
