import {execFileSync} from 'node:child_process';
import {copyFileSync} from 'node:fs';
import {join} from 'node:path';

// Electron 44's renderer fails after electron-builder's resedit rewrite.
// Start from the pinned executable and update only its icon through rcedit.
export function copyBrandedElectron(pristine, executable, project) {
  copyFileSync(pristine, executable);
  const rcedit = join(project, 'node_modules/electron-winstaller/vendor/rcedit.exe');
  execFileSync(rcedit, [executable, '--set-icon', join(project, 'icons/icon.ico')], {
    stdio:'inherit', windowsHide:true,
  });
}