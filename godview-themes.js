/* God View themes, shared by the page and the docs. Each theme gives a few colors; the rest are derived. Loaded in <head> so there is no flash. */
(function(){
  const T=[
    // id, label, light?, bg, text, muted, working, blocked, done, bad, [panel, line, line2]
    ['black','Black (default)',0,'#000000','#d6e2ee','#6a7b8e','#38e8ff','#ffb020','#4ade80','#ff5d6c','#000000','#1c1c1c','#333333'],
    ['matrix','Matrix',0,'#000000','#9dffb0','#2fa24a','#39ff14','#e5ff00','#00ff9c','#ff3b3b','#000000','#0b2a12','#145a26'],
    ['amber','Amber phosphor',0,'#000000','#ffb000','#a66f00','#ffd24a','#ff7a00','#c8ff3a','#ff4020','#000000','#2a1c00','#4a3200'],
    ['contrast','High contrast',0,'#000000','#ffffff','#bdbdbd','#00e5ff','#ffd600','#00e676','#ff5252','#000000','#5a5a5a','#8a8a8a'],
    ['dracula','Dracula',0,'#282a36','#f8f8f2','#6272a4','#8be9fd','#ffb86c','#50fa7b','#ff5555','#21222c','#343746','#44475a'],
    ['nord','Nord',0,'#2e3440','#d8dee9','#7b88a1','#88c0d0','#ebcb8b','#a3be8c','#bf616a','#2b303b','#3b4252','#4c566a'],
    ['solarized-dark','Solarized Dark',0,'#002b36','#93a1a1','#657b83','#2aa198','#b58900','#859900','#dc322f','#00252e','#0a3f4d','#124c5a'],
    ['solarized-light','Solarized Light',1,'#fdf6e3','#586e75','#839496','#1d8a82','#a57800','#6f8100','#dc322f','#eee8d5','#e4ddc6','#cfc8b0'],
    ['gruvbox-dark','Gruvbox Dark',0,'#282828','#ebdbb2','#928374','#8ec07c','#fabd2f','#b8bb26','#fb4934','#1d2021','#3c3836','#504945'],
    ['gruvbox-light','Gruvbox Light',1,'#fbf1c7','#3c3836','#7c6f64','#427b58','#b57614','#79740e','#9d0006','#f2e5bc','#ebdbb2','#d5c4a1'],
    ['tokyo-night','Tokyo Night',0,'#1a1b26','#c0caf5','#565f89','#7dcfff','#e0af68','#9ece6a','#f7768e','#16161e','#292e42','#3b4261'],
    ['catppuccin-mocha','Catppuccin Mocha',0,'#1e1e2e','#cdd6f4','#7f849c','#89dceb','#f9e2af','#a6e3a1','#f38ba8','#181825','#313244','#45475a'],
    ['catppuccin-latte','Catppuccin Latte',1,'#eff1f5','#4c4f69','#8c8fa1','#1f9fd6','#c97c10','#40a02b','#d20f39','#e6e9ef','#ccd0da','#bcc0cc'],
    ['one-dark','One Dark',0,'#282c34','#abb2bf','#5c6370','#56b6c2','#e5c07b','#98c379','#e06c75','#21252b','#333842','#3e4451'],
    ['monokai','Monokai',0,'#272822','#f8f8f2','#8a8672','#66d9ef','#fd971f','#a6e22e','#f92672','#1e1f1c','#3e3d32','#49483e'],
    ['rose-pine','Rosé Pine',0,'#191724','#e0def4','#6e6a86','#9ccfd8','#f6c177','#a3d9b1','#eb6f92','#1f1d2e','#26233a','#403d52'],
    ['everforest','Everforest',0,'#2d353b','#d3c6aa','#859289','#7fbbb3','#dbbc7f','#a7c080','#e67e80','#272e33','#3d484d','#475258'],
    ['github-dark','GitHub Dark',0,'#0d1117','#c9d1d9','#8b949e','#58a6ff','#d29922','#3fb950','#f85149','#010409','#21262d','#30363d'],
    ['github-light','GitHub Light',1,'#ffffff','#24292f','#57606a','#0969da','#9a6700','#1a7f37','#cf222e','#f6f8fa','#d0d7de','#afb8c1'],
    ['ayu-mirage','Ayu Mirage',0,'#1f2430','#cccac2','#707a8c','#73d0ff','#ffcc66','#d5ff80','#f28779','#1a1f29','#2b3040','#363d4f'],
    ['night-owl','Night Owl',0,'#011627','#d6deeb','#637777','#7fdbca','#ecc48d','#addb67','#ef5350','#010e1a','#122d42','#1d3b53'],
    ['kanagawa','Kanagawa',0,'#1f1f28','#dcd7ba','#727169','#7fb4ca','#e6c384','#98bb6c','#e82424','#16161d','#2a2a37','#363646'],
    ['synthwave','Synthwave 84',0,'#262335','#f4eefc','#848bbd','#36f9f6','#fede5d','#72f1b8','#fe4450','#241b2f','#34294f','#495495'],
    ['catppuccin-macchiato','Catppuccin Macchiato',0,'#24273a','#cad3f5','#8087a2','#91d7e3','#eed49f','#a6da95','#ed8796','#1e2030','#363a4f','#494d64'],
    ['tokyo-night-day','Tokyo Night Day',1,'#e1e2e7','#343b58','#5a6796','#007197','#8c6c3e','#587539','#c64343','#d0d5e3','#c4c8da','#a8aecb'],
    ['rose-pine-moon','Rosé Pine Moon',0,'#232136','#e0def4','#6e6a86','#9ccfd8','#f6c177','#a3d9b1','#eb6f92','#1f1d30','#393552','#56526e'],
    ['rose-pine-dawn','Rosé Pine Dawn',1,'#faf4ed','#4a4569','#797593','#286983','#a8690b','#4f7f52','#b4637a','#f2e9e1','#dfdad9','#cecacd'],
    ['everforest-light','Everforest Light',1,'#fdf6e3','#465258','#74836f','#2f7fa8','#a87000','#6e8200','#d23c39','#f4f0d9','#e6e2cc','#bdc3af'],
    ['ayu-dark','Ayu Dark',0,'#0b0e14','#bfbdb6','#6c7380','#39bae6','#ffb454','#aad94c','#f07178','#0d1017','#1b2029','#2d3640'],
    ['palenight','Palenight',0,'#292d3e','#bfc7d5','#7a81a8','#89ddff','#ffcb6b','#c3e88d','#f07178','#242837','#34394f','#4b5273'],
    ['cobalt2','Cobalt2',0,'#193549','#e1efff','#7f9fb8','#80fcff','#ffc600','#3ad900','#ff7a9e','#15232d','#1f4662','#35648a'],
    ['horizon','Horizon',0,'#1c1e26','#d5d8da','#6c6f93','#26bbd9','#fab795','#29d398','#e95678','#16161c','#2e303e','#44475e'],
    ['zenburn','Zenburn',0,'#3f3f3f','#dcdccc','#9c9c8c','#8cd0d3','#f0dfaf','#9fc59f','#f0a8a8','#383838','#4f4f4f','#6a6a6a'],
    ['oxocarbon','Oxocarbon',0,'#161616','#f2f4f8','#7b8390','#3ddbd9','#fddc69','#42be65','#ee5396','#101010','#262626','#393939'],
    ['flexoki-dark','Flexoki Dark',0,'#100f0f','#cecdc3','#878580','#3aa99f','#d0a215','#879a39','#de6358','#1c1b1a','#282726','#403e3c'],
    ['flexoki-light','Flexoki Light',1,'#fffcf0','#100f0f','#6f6e69','#24837b','#966f00','#66800b','#af3029','#f2f0e5','#e6e4d9','#cecdc3'],
    ['vesper','Vesper',0,'#101010','#f2f2f2','#7e7e7e','#99ffe4','#ffc799','#8fdba8','#ff8080','#0b0b0b','#232323','#343434'],
    ['deep-sea','Deep Sea',0,'#04161c','#cfebea','#5e8c90','#2fe6d0','#ffc15e','#7ce38b','#ff6f78','#031116','#0e2e36','#1b4a54'],
    ['ember','Ember',0,'#140c0a','#f5ddd0','#9c7b6c','#ff9a5c','#ffd75e','#a8d672','#ff5a4f','#100907','#2a1a15','#452b22'],
    ['ultraviolet','Ultraviolet',0,'#12081f','#eadfff','#8a74b0','#c792ff','#ffc857','#6ff2b0','#ff5c8a','#0e0619','#26153d','#42286a'],
    ['blueprint','Blueprint',0,'#0a2a5e','#e6f0ff','#8fb0de','#7fe0ff','#ffd166','#8ef0b5','#ff8a8a','#08234f','#1b4182','#2f5da8'],
    ['c64','Commodore 64',0,'#40318d','#e2ddff','#a79de6','#7fe3ec','#f0e76a','#a0ef8e','#ff9a8c','#372a7c','#5344a8','#7062c8'],
    ['handheld','Handheld',1,'#c6cfa1','#1f2a14','#4d5a35','#1f5a4a','#7a4b00','#2f6b1e','#8b1e1e','#b7c191','#a5b07f','#8b966a'],
    ['sakura','Sakura',1,'#fff5f7','#4a2f3a','#8a6674','#b83b72','#a86400','#3e7d4f','#c2233a','#fbe8ed','#f2d5dd','#ddb5c2'],
    ['paper','Paper',1,'#f7f7f4','#1a1a1a','#666662','#3a5a78','#8a5a00','#3f6b3f','#a12b2b','#edede8','#dcdcd5','#bdbdb5'],
  ];
  const hex=h=>[1,3,5].map(i=>parseInt(h.slice(i,i+2),16));
  const toHex=a=>'#'+a.map(v=>Math.max(0,Math.min(255,Math.round(v))).toString(16).padStart(2,'0')).join('');
  const mix=(a,b,t)=>{const x=hex(a),y=hex(b);return toHex(x.map((v,i)=>v+(y[i]-v)*t))};      // t=0 -> a, t=1 -> b
  function build(r){
    const [id,label,light,bg,text,muted,working,blocked,done,bad,panel,line,line2]=r;
    return {id,label,light:!!light,v:{
      bg,panel:panel||bg,panel2:mix(panel||bg,text,.05),line:line||mix(bg,text,.12),line2:line2||mix(bg,text,.24),text,muted,dim:mix(muted,bg,.5),
      working,blocked,done,bad,idle:mix(muted,bg,.15),unknown:mix(muted,bg,.5),soft:mix(text,bg,.25),loop:light?'#7c4dff':'#b79cff'}};
  }
  const THEMES=T.map(build),BY={};THEMES.forEach(t=>BY[t.id]=t);
  const KEY='gv.theme';
  function saved(){try{const v=localStorage.getItem(KEY);return BY[v]?v:'black'}catch(e){return 'black'}}
  function apply(id,save){
    const t=BY[id]||BY.black,r=document.documentElement.style,v=t.v;
    for(const k in v)r.setProperty('--'+k,v[k]);
    r.setProperty('--cyan',v.working);r.setProperty('--green',v.done);r.setProperty('--amber',v.blocked);r.setProperty('--red',v.bad);   // the docs page's names
    r.setProperty('color-scheme',t.light?'light':'dark');
    document.documentElement.setAttribute('data-theme',t.light?'light':'dark');
    const m=document.querySelector('meta[name=theme-color]');if(m)m.setAttribute('content',v.bg);
    window.GV_THEME={id:t.id,light:t.light,rgb:{working:hex(v.working),blocked:hex(v.blocked),idle:hex(v.idle),done:hex(v.done),unknown:hex(v.unknown),bad:hex(v.bad),text:hex(v.text),muted:hex(v.muted),bg:hex(v.bg),loop:hex(v.loop)}};
    if(save){try{localStorage.setItem(KEY,t.id)}catch(e){}}
    try{window.dispatchEvent(new CustomEvent('gv-theme',{detail:t.id}))}catch(e){}
    return t;
  }
  window.GV_THEMES=THEMES;window.gvApplyTheme=apply;window.gvSavedTheme=saved;
  apply(saved(),false);
})();
