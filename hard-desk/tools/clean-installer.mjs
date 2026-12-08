import { build as bundle } from 'esbuild';
import { build, Platform, Arch } from 'electron-builder';
import { execFileSync } from 'node:child_process';
import { copyFileSync, existsSync, mkdirSync, readFileSync, rmSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { copyBrandedElectron } from './brand-electron.mjs';

const here = join(dirname(fileURLToPath(import.meta.url)), '..');
const qa = !!process.env.HARD_CLEAN_QA_BUILD;
const version = JSON.parse(readFileSync(join(here, 'package.json'), 'utf8')).version;
const electron = JSON.parse(readFileSync(join(here, 'package.json'), 'utf8')).devDependencies.electron;
const electronDist = process.env.HARD_ELECTRON_DIST;
if (!electronDist || readFileSync(join(electronDist, 'version'), 'utf8').trim() !== electron) throw new Error('Pinned Electron distribution is required');
const out = join(here, 'clean-out');
rmSync(out, { recursive: true, force: true });
mkdirSync(out, { recursive: true });
const node = { bundle: true, platform: 'node', format: 'cjs', target: 'node22', external: ['electron', 'original-fs'], logLevel: 'warning' };
await bundle({ ...node, entryPoints: [join(here, 'src/clean/main.ts')], outfile: join(out, 'main.js') });
await bundle({ ...node, entryPoints: [join(here, 'src/clean/preload.ts')], outfile: join(out, 'preload.js') });
await bundle({ entryPoints: [join(here, 'clean-ui/clean.ts')], bundle: true, format: 'iife', target: ['chrome130'], outfile: join(out, 'clean.js'), logLevel: 'warning' });
await bundle({ entryPoints: [join(here, 'setup-ui/setup.css')], bundle: true, outfile: join(out, 'setup.css'), loader: { '.woff2': 'file', '.svg': 'dataurl' }, assetNames: 'fonts/[name]', logLevel: 'warning' });
copyFileSync(join(here, 'clean-ui/index.html'), join(out, 'index.html'));
copyFileSync(join(here, 'icons/icon.ico'), join(out, 'icon.ico'));
mkdirSync(join(here, 'installer/bin'), { recursive: true });
execFileSync(join(process.env.WINDIR, 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'), ['/nologo', '/target:winexe', '/platform:x64', '/reference:System.Web.Extensions.dll', '/reference:System.Security.dll', '/out:' + join(here, 'installer/bin/process-check.exe'), join(here, 'installer/process-check.cs')], { stdio: 'inherit' });
const selected = qa ? ['soft', 'manager'] : ['hard', 'soft', 'manager'];
const extraResources = [{ from: 'installer/bin/process-check.exe', to: 'process-check.exe' }];
for (const id of selected) {
  const source = join(here, 'setup-build', (qa ? 'qa-' : '') + id, 'application-installer.exe');
  const manifest = join(here, 'setup-build', (qa ? 'qa-' : '') + id, 'setup-payload.json');
  if (!existsSync(source) || !existsSync(manifest)) throw new Error('Build the inner NSIS first: ' + id);
  const data = JSON.parse(readFileSync(manifest, 'utf8'));
  if (data.product !== id || data.version !== version) throw new Error('Wrong payload: ' + id);
  extraResources.push({ from: source, to: 'product-installers/' + id + '.exe' }, { from: manifest, to: 'product-installers/' + id + '.json' });
}
const output = join(here, 'clean-installer', qa ? 'qa' : 'production');
rmSync(output, { recursive: true, force: true });
await build({
  targets: Platform.WINDOWS.createTarget(['portable'], Arch.x64), projectDir: here,
  config: {
    appId: 'ru.rimborso.hard.clean' + (qa ? '_setupqa' : ''),
    productName: 'Чистая установка — Хард, Софт, Руководитель',
    artifactName: 'clean-install-${version}-setup.${ext}',
    extraMetadata: { name: 'hard-clean-install', main: 'out/main.js' },
    directories: { output, buildResources: 'installer' },
    files: [{ from: 'clean-out', to: 'out' }, 'package.json'], asar: true, compression: 'normal',
    electronVersion: electron, electronDist, extraResources,
    win: { icon: 'icons/icon.ico', executableName: 'hard-clean-install', target: ['portable'], signExecutable: false },
    portable: { requestExecutionLevel: 'user', unpackDirName: true }, publish: null,
    afterSign: context => copyBrandedElectron(join(electronDist, 'electron.exe'), join(context.appOutDir, 'hard-clean-install.exe'), here,
      { ProductName: 'Чистая установка', FileDescription: 'Чистая установка Хард, Софт, Руководитель', OriginalFilename: 'clean-install-' + version + '-setup.exe', InternalName: 'hard-clean-install' }),
  }, publish: 'never',
});
console.log(JSON.stringify({ version, qa, products: selected, output, file: join(output, 'clean-install-' + version + '-setup.exe') }));
