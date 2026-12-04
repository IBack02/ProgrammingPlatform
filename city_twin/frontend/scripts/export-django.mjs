// Export a key-free production bundle into an existing Django app directory.
import fs from 'node:fs/promises';
import path from 'node:path';
const root=path.resolve(import.meta.dirname,'..');
const targetArg=process.argv.indexOf('--target');
if(targetArg<0 || !process.argv[targetArg+1])throw new Error('Use --target <existing city_twin Django app>');
const target=path.resolve(process.argv[targetArg+1]);
await fs.access(path.join(target,'apps.py'));
const dist=path.join(root,'dist');
let html=await fs.readFile(path.join(dist,'index.html'),'utf8');
if(!html.includes('/static/kyzylorda/assets/'))throw new Error('Run npm run build:dbug first');
// The target repo is public: refuse to export a bundle with a baked-in Google API key.
for(const f of await fs.readdir(path.join(dist,'assets'))){
 if(/AIza[0-9A-Za-z_-]{35}/.test(await fs.readFile(path.join(dist,'assets',f),'utf8')))throw new Error('Google API key found in dist/assets/'+f+': rebuild with npm run build:dbug');
}
const assets=path.join(target,'static','kyzylorda');
await fs.mkdir(assets,{recursive:true});
for(const entry of await fs.readdir(dist)){
 if(entry!=='index.html')await fs.cp(path.join(dist,entry),path.join(assets,entry),{recursive:true});
}
// The inert config is parsed by readEnv(); JSON is escaped by Django json_script.
html=html.replace('<head>', '<head>\n    {{ twin_config|json_script:"kyzylorda-config" }}\n    <style nonce="{{ csp_nonce }}"></style>');
html=html.replace(/<script\b(?![^>]*type="application\/json")/g,'<script nonce="{{ csp_nonce }}"');
html=html.replace(/<link\b/g,'<link nonce="{{ csp_nonce }}"');
const templates=path.join(target,'templates','city_twin');
await fs.mkdir(templates,{recursive:true});
await fs.writeFile(path.join(templates,'index.html'),html);
console.log('Django template and mounted static assets exported.');
