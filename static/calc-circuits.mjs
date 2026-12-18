// IEC resistor symbols, with the endpoints of each component at ±28 units.
const symbols = {
  R:'<path d="M-28 0h8m40 0h8"/><rect x="-20" y="-7" width="40" height="14"/>',
  L:'<path d="M-28 0h4q6 -18 12 0q6 -18 12 0q6 -18 12 0q6 -18 12 0h4"/>',
  C:'<path d="M-28 0h24m8 0h24M-4 -14v28M4 -14v28"/>',
  LED:'<path d="M-28 0h16m24 0h16M-12 -12v24l24 -12zM12 -13v26m-9 -29 12 -12m-5 0h5v5m0 6 12 -12m-5 0h5v5"/>'
};
const part=(kind,x,y,vertical=false)=>`<g transform="translate(${x} ${y}) rotate(${vertical?90:0})">${symbols[kind]}</g>`;
const wire=d=>`<path d="${d}"/>`;
const ground=(x,y)=>`<path d="M${x-10} ${y}h20m-16 4h12m-9 4h6"/>`;
const dot=(x,y)=>`<circle cx="${x}" cy="${y}" r="2.6" fill="currentColor"/>`;
const text=(x,y,str,align='middle')=>`<text x="${x}" y="${y}" text-anchor="${align}">${str}</text>`;
const label=(symbol,v,unit)=>symbol+' '+Number(v.toPrecision(5))+' '+unit;

function paired(kind,v,u) {
  const row=(x,y,k)=>part(kind,x,y)+text(x,y-17,label(kind,v[k],u));
  return text(55,49,'串联')+wire('M88 45H135m56 0h64m56 0h54')+
    row(163,45,'a')+row(283,45,'b')+text(55,120,'并联')+
    wire('M88 116h46m0 0V92h61m56 0h65v24m-182 0v26h61m56 0h65v-26h49')+
    dot(134,116)+dot(316,116)+row(223,92,'a')+part(kind,223,142)+text(223,166,label(kind,v.b,u));
}

function tap(top, bottom, high, low, out, loaded=false) {
  return text(66,101,'输入')+wire('M90 96h40m56 0h54v8m0 56v10')+
    part(top,158,96)+text(158,72,high)+dot(240,96)+part(bottom,240,132,true)+
    text(230,137,low,'end')+ground(240,170)+wire('M240 96h105')+text(351,101,out,'start')+
    (loaded ? wire('M305 96v8m0 56v10')+dot(305,96)+part('R',305,132,true)+ground(305,170)+text(329,139,'负载','start') : '');
}

function amp(v) {
  const inv=v.mode==='inv';
  return wire('M212 61v80l77 -40zM289 101h70m-46 0v-68h-49m-56 0h-38v47h42')+
    part('R',236,33)+text(236,19,label('Rf',v.rf,'kΩ'))+dot(170,80)+dot(313,101)+
    text(224,84,'−')+text(224,127,'+')+text(367,105,'Vout','start')+
    wire('M65 80h35m56 0h14m42 41h-54')+part('R',128,80)+text(128,61,label('R',v.rin,'kΩ'))+
    (inv ? text(55,85,'Vin','end')+wire('M158 121v25')+ground(158,146) :
      wire('M65 80v18')+ground(65,98)+text(150,125,'Vin','end'));
}

export function circuitView(id,v) {
  let content;
  switch(id) {
    case 'resistors': content=paired('R',v,'kΩ');break;
    case 'capacitors': content=paired('C',v,'µF');break;
    case 'inductors': content=paired('L',v,'µH');break;
    case 'opamp': content=amp(v);break;
    case 'divider': content=tap('R','R',label('R上',v.top,'kΩ'),label('R下',v.bottom,'kΩ'),'Vout',true);break;
    case 'ntc': content=tap('R','R',label('上拉',v.pull,'kΩ'),'NTC @ '+v.temp+' °C','Vout');break;
    case 'rc': content=tap('R','C',label('R',v.r,'kΩ'),label('C',v.c,'µF'),'Vc');break;
    case 'bode':
      if (v.kind==='rlc') return '';
      content=v.kind==='low'?tap('R','C',label('R',v.r,'Ω'),label('C',v.c,'nF'),'Vout'):
        tap('C','R',label('C',v.c,'nF'),label('R',v.r,'Ω'),'Vout');break;
    case 'led':
      content=text(63,99,v.v+' V')+wire('M90 94h35m56 0h50m56 0h58v36')+ground(345,130)+
        part('R',153,94)+text(153,70,'限流电阻')+part('LED',259,94)+text(259,126,'LED × '+v.n);break;
    case 'i2c':
      content=text(180,22,v.v+' V')+wire('M180 29v15m0 56v23m-80 0h228m-58 0v3m0 56v2')+
        part('R',180,72,true)+text(206,78,'Rp','start')+dot(180,123)+dot(270,123)+
        text(90,127,'SDA / SCL','end')+part('C',270,154,true)+ground(270,184)+
        text(290,158,label('Cb',v.cap,'pF'),'start');break;
    default: return '';
  }
  return `<details class="ec-topology"><summary>查看电路接法</summary><svg viewBox="0 0 430 199" role="img" aria-label="电路接法">
    <g class="ec-wire">${content}</g></svg></details>`;
}
