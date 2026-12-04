import { build, Platform, Arch } from 'electron-builder';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { createReadStream, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { products, releaseUrl } from './products.mjs';
import { auditRuntimeDependencies } from './runtime-dependencies.mjs';

const here = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const config = JSON.parse(readFileSync(join(here, 'package.json'), 'utf8'));
const qa = Boolean(process.env.HARD_TRANSITION_QA_ORIGIN);
const output = qa ? 'transition-qa' : 'transition-payloads';
const source = execFileSync('git', ['diff', '--binary', '--', 'hard-desk'], { cwd: dirname(here) });
const sourceHash = createHash('sha256').update(source).digest('hex');
const electronDist = process.env.HARD_ELECTRON_DIST;
if (!electronDist || readFileSync(join(electronDist, 'version'),'utf8').trim() !== config.devDependencies.electron)
  throw new Error('Provide the pinned local Electron distribution');
mkdirSync(join(here, 'installer/bin'), { recursive: true });
execFileSync(join(process.env.WINDIR,'Microsoft.NET/Framework64/v4.0.30319/csc.exe'),[
  '/nologo', '/target:winexe', '/platform:x64', '/reference:System.Web.Extensions.dll', '/reference:System.Security.dll',
  '/out:' + join(here, 'installer/bin/process-check.exe'), join(here, 'installer/process-check.cs'),
], { stdio: 'inherit' });

for (const id of ['hard', 'soft']) {
  const product = products[id];
  const productName = qa ? `Rimborso Transition QA ${id}` : product.name;
  execFileSync(process.execPath, [join(here, 'build.mjs')], { cwd: here, env: { ...process.env, HARD_PRODUCT: id }, stdio: 'inherit' });
  await build({ targets: Platform.WINDOWS.createTarget(['nsis'], Arch.x64), projectDir: here, publish: 'never', config: {
    appId: product.appId + (qa ? '.transition.qa' : ''), productName, artifactName: `${id}-\${version}-setup.\${ext}`,
    extraMetadata: { name: qa ? `rimborso-transition-qa-${id}` : `hard-${id}`, description: product.description },
    directories: { output: `${output}/${id}`, buildResources: 'installer' },
    files: ['out/**/*', 'package.json'], asar: true, compression: qa ? 'store' : 'normal',
    electronDist, electronVersion: config.devDependencies.electron,
    extraResources: [{ from: 'installer/bin/process-check.exe', to: 'process-check.exe' }],
    win: { icon: 'icons/icon.ico', executableName: qa ? `rimborso-transition-qa-${id}` : `hard-${id}`, signExecutable: false },
    nsis: { oneClick: false, perMachine: false, allowElevation: false, allowToChangeInstallationDirectory: false,
      installerLanguages: ['ru_RU'], language: '1049', createDesktopShortcut: false,
      createStartMenuShortcut: false, shortcutName: productName, uninstallDisplayName: productName,
      deleteAppDataOnUninstall: false, include: 'installer/brand.nsh', runAfterFinish: false, differentialPackage: false },
    publish: { provider: 'generic', url: qa ? process.env.HARD_TRANSITION_QA_ORIGIN + '/feed/' : releaseUrl, channel: id,
      useMultipleRangeRequest: false },
  } });
  console.log('Packaged runtime audited:', id, auditRuntimeDependencies(join(here, output, id, 'win-unpacked/resources/app.asar')));
  const file = join(here, output, id, `${id}-${config.version}-setup.exe`);
  const digest = createHash('sha256');
  for await (const chunk of createReadStream(file)) digest.update(chunk);
  writeFileSync(file + '.build.json', JSON.stringify({ product: id, version: config.version, qa,
    source: sourceHash, sha256: digest.digest('hex') }, null, 2));
}
