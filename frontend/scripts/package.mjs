import { cp, mkdir, readdir, rm } from 'node:fs/promises';
import { resolve } from 'node:path';
const source=resolve('dist'), target=resolve('../src/seal/server/static');
if(!target.endsWith('seal/server/static') && !target.endsWith('seal\\server\\static')) throw Error('Unexpected static directory');
await mkdir(target,{recursive:true});
// Only this frontend owns the static directory. Remove stale hashed assets on rebuild.
for(const entry of await readdir(target)) await rm(resolve(target,entry),{recursive:true,force:true});
await cp(source,target,{recursive:true});
console.log('Packaged static assets:',target);
