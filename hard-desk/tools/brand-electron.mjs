import {execFileSync} from 'node:child_process';
import {copyFileSync, readFileSync} from 'node:fs';
import {join} from 'node:path';

// Electron 44's renderer fails after electron-builder's resedit rewrite.
// Start from the pinned executable and update its icon and name through rcedit.
export function copyBrandedElectron(pristine, executable, project, identity = {}) {
  copyFileSync(pristine, executable);
  const rcedit = join(project, 'node_modules/electron-winstaller/vendor/rcedit.exe');
  const version = JSON.parse(readFileSync(join(project, 'package.json'))).version;
  // Windows shows these in Task Manager, file properties and alerts.
  const args = [executable, '--set-icon', join(project, 'icons/icon.ico'),
    '--set-file-version', version, '--set-product-version', version,
    '--set-version-string', 'CompanyName', 'Rimborso'];
  for (const [key, value] of Object.entries(identity)) args.push('--set-version-string', key, value);
  execFileSync(rcedit, args, {stdio:'inherit', windowsHide:true});
}
