// Capture a live instrument frame when the menu opens. Inline the computed
// SVG paint styles so an exported calculation plot also works outside the app.
const ns = 'http://www.w3.org/2000/svg';
const svgSelector = '.ec-page svg';
const canvasSelector = '.view canvas, #rpChart, #rpNav';
const paint = ['fill', 'fill-opacity', 'stroke', 'stroke-width', 'stroke-opacity',
  'stroke-linecap', 'stroke-linejoin', 'stroke-dasharray', 'opacity', 'font-family',
  'font-size', 'font-weight', 'text-anchor', 'dominant-baseline', 'paint-order'];
let menu, origin;

function background(el) {
  for (let p=el;p;p=p.parentElement) {
    const color=getComputedStyle(p).backgroundColor;
    if (color !== 'rgba(0, 0, 0, 0)' && color !== 'transparent') return color;
  }
  return getComputedStyle(document.body).getPropertyValue('--panel').trim() || '#17191b';
}

function svgSnapshot(el, name) {
  const box=el.viewBox.baseVal;
  const svg=el.cloneNode(true);
  const src=[el,...el.querySelectorAll('*')], dest=[svg,...svg.querySelectorAll('*')];
  src.forEach((node,i)=>{
    const css=getComputedStyle(node);
    for (const key of paint) dest[i].style.setProperty(key,css.getPropertyValue(key));
    dest[i].removeAttribute('class');
    dest[i].removeAttribute('data-samples');
  });
  // Add a caption inside the image so units and curve legends travel with it.
  const caption=el.closest('figure')?.querySelector('figcaption')?.textContent || name;
  const lines=caption.match(new RegExp('.{1,'+Math.max(15,Math.floor(box.width/13))+'}','gu')) || [];
  const extra=lines.length*16+8;
  svg.setAttribute('viewBox',[box.x,box.y-extra,box.width,box.height+extra].join(' '));
  svg.setAttribute('width',box.width);
  svg.setAttribute('height',box.height+extra);
  const rect=document.createElementNS(ns,'rect');
  for (const [key,val] of Object.entries({x:box.x,y:box.y-extra,width:box.width,height:box.height+extra,fill:background(el)})) rect.setAttribute(key,val);
  svg.prepend(rect);
  lines.forEach((line,i)=>{
    const text=document.createElementNS(ns,'text');
    text.setAttribute('x',box.x+8); text.setAttribute('y',box.y-extra+15+i*16);
    text.setAttribute('fill',getComputedStyle(el).color);
    text.setAttribute('font-size','12'); text.textContent=line;
    svg.append(text);
  });
  return new Blob([new XMLSerializer().serializeToString(svg)],{type:'image/svg+xml;charset=utf-8'});
}

function download(blob, name) {
  if (!blob) throw new Error('浏览器未生成图像文件。');
  const url=URL.createObjectURL(blob), link=document.createElement('a');
  link.href=url; link.download=name; document.body.append(link); link.click(); link.remove();
  setTimeout(()=>URL.revokeObjectURL(url),30000);
}

function close(restore=false) {
  menu?.remove(); menu=null;
  if (restore && origin?.isConnected) origin.focus({preventScroll:true});
}

function open(el, x, y, target) {
  if (!el) return;
  close();
  origin=target;
  const vector=el instanceof SVGSVGElement;
  const name=((el.closest('[data-calc]')?.querySelector('.ec-results h2')?.textContent || '')+' '+(el.getAttribute('aria-label') || el.closest('.card')?.querySelector('h2')?.textContent ||
    document.title.split(' · ')[0])).trim().replace(/[\\/:*?"<>|]/g,'-').slice(0,65);
  let snapshot, canvas;
  if (vector) snapshot=svgSnapshot(el,name);
  else {
    canvas=document.createElement('canvas');
    canvas.width=el.width; canvas.height=el.height;
    const ctx=canvas.getContext('2d');
    ctx.fillStyle=background(el); ctx.fillRect(0,0,canvas.width,canvas.height); ctx.drawImage(el,0,0);
  }
  menu=document.createElement('div'); menu.className='plot-export-menu';
  menu.setAttribute('role','menu'); menu.setAttribute('aria-label','导出图像');
  for (const ext of vector?['png','svg']:['png']) {
    const b=document.createElement('button'); b.type='button'; b.setAttribute('role','menuitem');
    b.textContent='导出 '+ext.toUpperCase()+' 图片';
    b.onclick=async()=>{
      close(true);
      try {
        if (ext==='svg') return download(snapshot,name+'.svg');
        if (vector) {
          const img=new Image(), url=URL.createObjectURL(snapshot);
          try {
            img.src=url; await img.decode();
            canvas=document.createElement('canvas');
            const scale=Math.max(2,1200/img.naturalWidth);
            canvas.width=Math.ceil(img.naturalWidth*scale); canvas.height=Math.ceil(img.naturalHeight*scale);
            canvas.getContext('2d').drawImage(img,0,0,canvas.width,canvas.height);
          } finally { URL.revokeObjectURL(url); }
        }
        download(await new Promise(resolve=>canvas.toBlob(resolve,'image/png')),name+'.png');
      } catch (e) { window.Lab.toast('图片导出失败：'+e.message,'error'); }
    };
    menu.append(b);
  }
  document.body.append(menu);
  menu.style.left=Math.max(4,Math.min(x,innerWidth-menu.offsetWidth-6))+'px';
  menu.style.top=Math.max(4,Math.min(y,innerHeight-menu.offsetHeight-6))+'px';
  menu.firstElementChild.focus({preventScroll:true});
}

document.addEventListener('contextmenu',e=>{
  if (e.defaultPrevented) return; // Preserve instrument-specific cursor/channel menus.
  const el=e.target.closest(svgSelector+', '+canvasSelector);
  if (el) { e.preventDefault(); open(el,e.clientX,e.clientY,el); }
});
document.addEventListener('pointerdown',e=>{ if (menu && !menu.contains(e.target)) close(); });
document.addEventListener('keydown',e=>{
  if (!menu) return;
  if (e.key==='Escape') { e.preventDefault();close(true); }
  else if (e.key==='ArrowDown' || e.key==='ArrowUp') {
    e.preventDefault();
    const buttons=[...menu.children], i=buttons.indexOf(document.activeElement);
    buttons[(i+(e.key==='ArrowDown'?1:-1)+buttons.length)%buttons.length].focus();
  } else if(e.key==='Tab') close();
});
window.addEventListener('resize',()=>close());
document.addEventListener('click',e=>{
  const button=e.target.closest('[data-export-plot]');
  if (!button) return;
  const el=button.dataset.exportPlot ? button.closest('.card').querySelector(button.dataset.exportPlot) : button.nextElementSibling;
  const rect=button.getBoundingClientRect();
  open(el,rect.left,rect.bottom,button);
});

export function addExportButtons(root) {
  for (const svg of root.querySelectorAll('svg')) {
    if (svg.previousElementSibling?.hasAttribute('data-export-plot')) continue;
    const b=document.createElement('button'); b.type='button'; b.className='btn btn-sm plot-export-btn';
    b.dataset.exportPlot=''; b.textContent='导出图像'; b.title='导出 PNG 或 SVG，也可右键点击图形';
    svg.before(b);
  }
}
