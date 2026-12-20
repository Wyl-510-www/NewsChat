// 根据实际验收清单生成 C 负责的第 1、2 页；不填入未测的模型或正式评测成绩。
const fs = require('fs');
const path = require('path');
const PptxGenJS = require('pptxgenjs');
const { applyTheme } = require(path.join(process.env.PPTX_SKILL_DIR || 'C:/Users/wangjia/.codex/skills/pptx', 'scripts/apply_theme.js'));
const manifest = JSON.parse(fs.readFileSync(path.join(__dirname, 'manifest.json'), 'utf8'));
const THEME = {name:'NewsChat Teal',headFontFace:'Microsoft YaHei',bodyFontFace:'Microsoft YaHei',colors:{
  dk1:'102D30',lt1:'FFFFFF',dk2:'35575A',lt2:'EFF7F5',accent1:'087F78',accent2:'E8AB54',accent3:'5B8E82',
  accent4:'79C2B5',accent5:'536B70',accent6:'B6DCD1',hlink:'087F78',folHlink:'536B70'}};
const pres = new PptxGenJS();
pres.layout = 'LAYOUT_WIDE';
pres.author = 'NewsChat C';
pres.subject = 'C 数据模块交接；正式评测与全组幻灯片合并尚待队友材料';
pres.title = '闻讯 NewsChat · C 数据模块';
pres.lang = 'zh-CN';
pres.theme = {headFontFace:THEME.headFontFace,bodyFontFace:THEME.bodyFontFace};
const C = pres.SchemeColor;
pres.defineSlideMaster({title:'COVER',background:{color:C.text1},objects:[
  {placeholder:{options:{name:'title',type:'title',x:.65,y:.65,w:11.8,h:.7,fontSize:40,bold:true,color:C.background1,margin:0}}},
  {text:{text:'NewsChat  /  C 数据模块  /  课程项目',options:{x:.65,y:6.93,w:11.8,h:.25,fontSize:10,color:C.accent6,margin:0,isTextBox:true}}}
],slideNumber:{x:12,y:6.93,w:.6,h:.25,color:C.accent6,fontSize:10}});
pres.defineSlideMaster({title:'CONTENT',background:{color:C.background1},objects:[
  {placeholder:{options:{name:'title',type:'title',x:.65,y:.65,w:12,h:.7,fontSize:35,bold:true,color:C.text1,margin:0}}},
  {text:{text:`数据快照 ${manifest.snapshot_version}  /  来源为第三方 RSS 聚合及媒体原文`,options:{x:.65,y:6.93,w:11.5,h:.25,fontSize:10,color:C.text2,margin:0,isTextBox:true}}}
],slideNumber:{x:12,y:6.93,w:.6,h:.25,color:C.text2,fontSize:10}});
function text(slide, value, x,y,w,h, opts={}) {
  slide.addText(value,{x,y,w,h,fontSize:18,color:C.text1,margin:0,breakLine:false,isTextBox:true,...opts});
}
function box(slide,x,y,w,h,fill,name) {
  slide.addShape(pres.ShapeType.roundRect,{x,y,w,h,rectRadius:.12,fill:{color:fill},line:{color:fill},objectName:name});
}
pres.addSection({title:'C 负责的第 1、2 页'});
let slide = pres.addSlide({masterName:'COVER',sectionTitle:'C 负责的第 1、2 页'});
slide.addText('闻讯 NewsChat',{placeholder:'title'});
text(slide,'从真实新闻到可追溯的连续问答',.65,1.58,7.1,.65,{fontSize:25,color:C.accent6});
text(slide,'同一个“第二条”，刷新新闻后还能找对吗？',.65,2.48,6.3,1.2,{fontSize:29,bold:true,color:C.background1});
text(slide,'保留来源、原文链接与稳定 ID，\n让追问和比较始终落到同一篇材料。',.65,4.05,6.3,1.05,{fontSize:21,color:C.background1,paraSpaceAfter:10});
text(slide,'上游贡献：TrendSonar 的采集与存储实现\n课程改造：稳定编号、分源记录、离线快照',.65,5.62,6.7,.75,{fontSize:15,color:C.accent6});
const cards=[['1','ID 2','人民网 · 人工智能合作组织'],['2','ID 39','新华社 · 同主题详细报道'],['3','ID 3','人民网 · 南极科考装备']];
cards.forEach((v,i)=>{
  box(slide,8.05,2.05+i*1.18,4.55,.95,C.background2,`新闻卡片 ${i+1}`);
  text(slide,v[0],8.3,2.22+i*1.18,.45,.45,{fontSize:26,bold:true,color:C.accent1});
  text(slide,v[1],9,2.2+i*1.18,3.25,.3,{fontSize:19,bold:true});
  text(slide,v[2],9,2.6+i*1.18,3.25,.25,{fontSize:12});
});
text(slide,'“第二条” → 上一轮清单 → ID 39',8.05,5.94,4.6,.45,{fontSize:17,color:C.accent2,bold:true});
slide.addNotes('第 1 页：先向听众提问“第二条说了什么”。序号属于当时展示的清单，不是数据库 ID。此处为真实快照中的三个 ID：2、39、3。人民网分发的相关稿件原署名新华社，不能把转载说成独立采访或不同立场。上游 TrendSonar 作者 ACE，MIT 许可证保留在仓库根目录。B/E 负责模型与检索；本页没有声称它们已完成。');
slide = pres.addSlide({masterName:'CONTENT',sectionTitle:'C 负责的第 1、2 页'});
slide.addText('C 数据链路已可离线复现',{placeholder:'title'});
const stats=[['141','条真实入库新闻'],['3','个渠道首次成功'],['10','条原文核查并补正文']];
stats.forEach((v,i)=>{
  box(slide,.65+i*4.17,1.63,3.83,1.22,C.background2,`验收数字 ${i+1}`);
  text(slide,v[0],.9+i*4.17,1.78,1.25,.6,{fontSize:37,bold:true,color:C.accent1});
  text(slide,v[1],2.13+i*4.17,1.95,2.05,.5,{fontSize:16});
});
const steps=['人民网 / 新华社\nReadhub 备用','RSS / Atom\n解析与清洗','SQLite\n新闻 + 采集日志','固定快照\n原 ID 与顺序','B / E\n列表与按 ID 查询'];
steps.forEach((v,i)=>{
  const x=.65+i*2.54;
  box(slide,x,3.37,2.2,1.02,i===2?C.accent1:C.background2,`数据流程 ${i+1}`);
  text(slide,v,x+.15,3.58,1.9,.6,{fontSize:15,color:i===2?C.background1:C.text1,align:'center'});
  if(i<4) text(slide,'→',x+2.22,3.65,.3,.3,{fontSize:18,color:C.accent1});
});
text(slide,'编号与去重',.65,4.98,3.7,.4,{fontSize:21,bold:true,color:C.accent1});
text(slide,'同 URL 跳过；跨渠道报道分别保留。\n同一快照导入两次，第二次新增 0 条。',.65,5.52,5.8,.85,{fontSize:17});
text(slide,'质量与失败记录',7,4.98,5.5,.4,{fontSize:21,bold:true,color:C.accent1});
text(slide,'12 条发布时间未知，按空值保存。\nReadhub 二次超时，其他来源继续完成。',7,5.52,5.6,.85,{fontSize:17});
slide.addNotes(`第 2 页：本次快照 ${manifest.snapshot_version}，导出时间 ${manifest.exported_at}。人民网 30 条、新华社 100 条、Readhub 11 条。首次 141 条；第二次 0 新增、130 重复，Readhub 超时。原文抽查 12 条，其中 10 条标题、域名和时间一致，另 2 条证书错误保留失败。正文 10、仅摘要 130、仅标题 1、未知发布时间 12。快照导入二次新增零且 ID/顺序一致。24 轮记录是自拟联调，正式 01-04 题集未收到，不作正式成绩展示。来源、条数与版本应在全组冻结时再复核。`);
(async()=>{
 const out=path.join(__dirname,'C_第1-2页.pptx');
 await pres.writeFile({fileName:out});
 await applyTheme(out,THEME);
 console.log(out);
})();
