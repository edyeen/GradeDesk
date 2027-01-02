"use client";
import {useState,useRef} from "react";
import {Monitor,Smartphone,ScanLine,Printer,PrinterCheck,Download,Check,ChevronRight,BookOpen,MessageSquareText,Layers,ChartNoAxesCombined,FileCheck2,ExternalLink,Menu,X} from "lucide-react";
const repo="https://github.com/edyeen/GradeDesk";
const exe=repo+"/releases/download/v3.0.0-alpha.14/GradeDesk-3.0.0-alpha.14-Windows-x64.exe";
const mac=repo+"/releases/download/v3.0.0-alpha.8/GradeDesk-3.0.0-alpha.8-macOS-arm64.dmg";
const mirror="";
const devices=["电脑","手机","独立扫描仪","彩色打印机","打印扫描一体机"];
const icons=[Monitor,Smartphone,ScanLine,Printer,PrinterCheck];
const features=[
 ["整叠导入","教师答案卷放在最前面，接着放学生卷。也可以把照片或 PDF 导入电脑。"],
 ["识别与批改","核对参考答案和答题框后，AI 按题批改。看不清的字、划改和有分歧的题会集中列出。"],
 ["老师核对","用「疑点快刷」查看局部放大图，按 1 判对、2 判错、3 标未作答、4 判半对。可展开整卷查看。"],
 ["批注与个人练习","可导出批注或在原卷上套印。Windows 版可按学生查看多次作业中的易错考点，生成个人订正单和巩固题。"]
];
const plans=[
 ["电脑 + 手机","先拍照试批","拍全四角，避免阴影。把照片传到 电脑，或导入现有 PDF。无需购置扫描仪。"],
 ["整班双面作业","汉王 HW-3125","双面扫描，搭配奔图 ST313W 彩印时需手动翻面。用自己常用的纸测一下连续进纸和套印偏移。"],
 ["打印扫描一体机","爱普生 L5298","可用自动输稿器批量扫描。双面练习分两次进纸，先用两张纸确认正背面配对顺序。"]
];
export default function Home(){
 const [d,set]=useState([true,false,false,false,false,false]);
 const [menu,toggle]=useState(false);
 const dialog=useRef<HTMLDialogElement>(null);
 const [photo,show]=useState<string[]>([]);
 const gallery=[["whole","整卷预览与核对","整卷批注及右侧错题判定理由"],["quick","疑点快刷 · 核对划改","学生划掉 eaf 后重写 easier 的局部放大图"],["marks","红勾与红圈落位","选择题、单词填空及重写答案的红笔批注"],["report","全班讲评卷","班级分数分布、蓝色参考答案和红色逐题正确率"],["overlay","红勾怎样印回原卷？","学生原卷、单独的红色批注层与套印成品三步对照"]];

 const [pc,phone,scan,print,aio,color]=d, scanner=scan||aio, red=print||(aio&&color);
 function change(i:number){const next=d.map((v,n)=>i===n?!v:v);if(!next[4])next[5]=false;set(next)}


 return <>
 <header><div className="wrap bar"><a className="brand" href="#home"><span/>纸羽 <b>GradeDesk</b></a>
 <nav className={menu?"open":""} onClick={()=>toggle(false)}><a href="#preview">效果预览</a><a href="#product">产品功能</a><a href="#setup">搭建教程</a><a href="#plans">设备参考</a><a href="#feedback">问题反馈</a></nav>
 <a className="git" href={repo} target="_blank" rel="noreferrer"><svg width="22" height="22" viewBox="0 0 24 24" fill="currentColor"><path d="M12 .8a11.4 11.4 0 0 0-3.6 22.2c.6.1.8-.2.8-.5v-2c-3.3.7-4-1.4-4-1.4-.5-1.4-1.3-1.7-1.3-1.7-1.1-.8.1-.8.1-.8 1.2.1 1.8 1.2 1.8 1.2 1 1.8 2.7 1.3 3.4 1 .1-.7.4-1.2.7-1.5-2.6-.3-5.4-1.3-5.4-5.7 0-1.3.5-2.4 1.3-3.2-.2-.3-.6-1.6.1-3.2 0 0 1-.3 3.4 1.2a12 12 0 0 1 6.2 0C17.9 5 19 5.3 19 5.3c.6 1.6.2 2.9.1 3.2.8.8 1.2 1.9 1.2 3.2 0 4.4-2.7 5.4-5.4 5.7.5.4.9 1.1.9 2.1v3c0 .3.2.6.8.5A11.4 11.4 0 0 0 12 .8"/></svg>GitHub<ExternalLink size={15}/></a>
 <button className="mobile" aria-label="展开导航" aria-expanded={menu} onClick={()=>toggle(!menu)}>{menu?<X/>:<Menu/>}</button></div></header>
 <main id="home"><div className="wash"><section className="wrap hero">
 <div><div className="eyebrow"><i/> 免费开源 · Windows 和 Mac 桌面版</div>
 <h1>AI 批改作业，<br/><em>红勾印回原卷。</em></h1>
 <p>把整班纸质作业交给纸羽，集中核对有疑问的题目。<br className="large"/>从批改到讲评，学生依然能拿到自己的那张练习纸。</p>
 <div className="actions"><a className="btn" href={exe}><Download size={20}/>Windows 64 位</a><a className="btn light" href={mac}><Download size={20}/>Mac 苹果芯片</a><a className="btn light" href="#setup"><BookOpen size={19}/>查看搭建教程</a>{mirror&&<a className="btn light" href={mirror}>备用下载</a>}</div>
 <div className="start-links"><a href="./guide.html?v=313">新手图文教程</a><a href="./guide.pdf?v=313" download="纸羽-教师图文入门.pdf">下载 PDF</a><a href="./practice.zip" download="纸羽-模拟练习.zip">下载练习卷</a></div>
 <small>Windows Alpha.14 预览版 · Mac 第八次预览版 · 无需安装 Python　<a href={repo+"/releases"}>全部版本</a></small><small>Windows 未签名，Mac 未经 Apple 公证。请核实来源，先用样卷试批。</small></div>
 <div className="art" role="img" aria-label="纸羽识别英语练习上的手写单词和选择题，并在原卷上标出红勾与错题圈"/></section></div>
<section className="wrap" id="preview"><h2>从核对到出纸</h2><p>真实英语作业匿名演示（点击可放大查看细节）</p>
<div className="gallery">{gallery.map(item=><button key={item[0]} onClick={()=>{show(item);dialog.current?.showModal();dialog.current?.scrollTo(0,0)}}><img loading="lazy" src={"./"+item[0]+".png"} alt={item[2]}/><strong>{item[1]}</strong><span>放大 ↗</span></button>)}</div>
<dialog aria-label={photo[1]} ref={dialog} onClick={e=>{if(e.target===dialog.current)dialog.current.close()}}><button aria-label="关闭预览" onClick={()=>dialog.current?.close()}><X/></button>{photo.length>0&&<img key={photo[0]} alt={photo[2]} src={"./"+photo[0]+".png"} onClick={e=>e.currentTarget.classList.toggle("actual")}/>}</dialog>
</section> <div className="tint"><section id="product" className="wrap"><h2>从收作业到讲评</h2><div className="grid">{features.map(([title,desc],i)=>{const Icon=[Layers,ScanLine,FileCheck2,ChartNoAxesCombined][i];return <article key={title}><Icon/><h3>{title}</h3><p>{desc}</p></article>})}</div><p>AI 仍可能读错手写字母、涂改或跨行作答。新题型请先小批试用，抽查已判结果。</p><p><a href={repo+"/releases/tag/v3.0.0-alpha.14"}><b>Windows Alpha.14 更新说明 ↗</b></a>　新建普通练习可选「数学 v1.2」。应用题按整题定位，逐问核对，红勾优先放在算式旁的留白。第 3 步可开启「核读末行」，默认关闭。开启后，末行图片会另发给所选模型，每面最多增加 1 次调用，可能另计费。</p>
 <p><b>答题卡</b>　Windows 配合同版空白卡可在本机批改纯涂卡。只批改和打印时无需原题。第 5 步归档学情时，可复用第 1 步的完整试题，或补传同版 PDF、图片并逐题核对。未标注考点的题只记成绩。AI 识别混合示范卡时，可能向所选模型发送手写题所在面的整页图像。请先移除姓名、学号等信息。</p>
 <p><b>边扫边批</b>　Windows 下需用单面模板和单面输稿器（汉王 WebScan 或 NAPS2 的 WIA / TWAIN）。驱动逐页交图时可边扫边批，整叠交图时要等扫描结束。</p></section></div>
 <section id="setup" className="wrap setup">
 <aside className="starter"><div><strong>第一次用，先试批两份</strong><p>用模拟卷试批、导出，无需扫描仪。教程截图取自 Windows Alpha.9，请点本页「Windows 64 位」下载。<a href={repo+"/blob/main/%E5%85%88%E8%AF%BB%E8%BF%99%E9%87%8C.md#%E7%AD%94%E9%A2%98%E5%8D%A1%E5%A6%82%E4%BD%95%E5%BD%92%E6%A1%A3"}>新版答题卡归档与个人练习</a></p></div>
 <div className="actions"><a className="btn" href="./guide.html?v=313"><BookOpen size={18}/>在线阅读</a><a className="btn light" href="./guide.pdf?v=313" download="纸羽-教师图文入门.pdf">下载 PDF</a><a className="btn light" href="./practice.zip" download="纸羽-模拟练习.zip">模拟练习卷</a></div></aside>
 <h2>你手边有哪些设备？</h2><p>勾选已有设备，可多选。下方会显示适合你的搭建步骤。</p>
 <div className="equipment">{devices.map((name,i)=>{const Icon=icons[i];return <button key={name} aria-pressed={d[i]} onClick={()=>change(i)}><Icon size={30} strokeWidth={1.6}/>{name}<span>{d[i]&&<Check size={14} strokeWidth={3}/>}</span></button>})}</div>
 {aio&&<label><input type="checkbox" checked={color} onChange={()=>change(5)}/> 一体机支持彩色打印</label>}
 <div className="guide"><div><strong>{!pc?"先准备一台电脑":scanner?"扫描导入":phone?"手机拍照导入":"PDF 或图片导入"}{pc&&(red?" · 原卷彩印":" · 导出 PDF")}</strong><a href="#plans">查看设备建议<ChevronRight size={16}/></a></div>
 {!pc&&<p className="notice">纸羽支持 Windows 64 位电脑和苹果芯片 Mac。手机可拍照传卷，无法独立完成批改。可以先借用学校的电脑，再按下面的步骤试用。</p>}
 <ol>
 <li><b>下载并启动</b>　<a href={exe}>Windows</a> 双击 EXE，<a href={mac}>苹果芯片 Mac</a> 打开 DMG 后拖入「应用程序」。在「设备与纸张」勾选设备，选择实际纸型，例如 A4 或 16K。</li>
 <li><b>连接 AI</b>　Windows Alpha.14 可单独使用自定义 OpenAI 兼容网关或本机 Ollama 的视觉模型。火山方舟默认沿用所选模型或接入点拆题，复核和终审可分层使用其他模型。请核对各步骤的模型设置。<br/>
 如用百炼，请先<a href="https://help.aliyun.com/zh/model-studio/get-api-key" target="_blank" rel="noreferrer">创建 API Key</a>。创建成功后，<b>先别关窗口，立即复制完整密钥并安全保存。</b>新版密钥只完整显示一次，关闭后无法再复制完整内容。没保存请重置或重新创建。在纸羽的模型配置中选择百炼，粘贴完整密钥，通过 5 位数字读图测试后保存。联网会发送相关图文，可能计费，请先用匿名样卷。</li>
 <li><b>导入两三份试卷试批</b>　{scanner?<>Mac 请用「图像捕捉」扫描并导入文件。Windows 直连请安装厂商驱动和 <a href="https://www.naps2.com/download" target="_blank" rel="noreferrer">NAPS2</a>，选中扫描设备。教师答案卷排第一，学生卷依次放好。用 300 dpi 彩色扫描，双面保留空白页。{phone&&"也可以用手机扫码上传照片。"}</>:phone?"手机与电脑接入同一局域网，按电脑提示扫码，先拍教师答案卷，再拍学生卷。纸面铺平、四角拍全。也可以传到电脑再按文件名导入。":"先用现有 PDF 或按页码排好序的图片。新建作业，导入教师答案卷或空白试卷，再导入学生卷。没有文件时，可先用学校的复印机扫描成 PDF。"}</li>
 <li><b>确认后再批整班</b>　检查参考答案、题号和答题框。先试批一份，确认无串题再继续。到「核对疑点」逐题确认。</li>
 <li><b>{red?"把批注印回原卷":"在电脑上看结果"}</b>　{red?<>Mac 可导出批注 PDF 后按实际大小打印。Windows 直接打印需 <a href="https://www.sumatrapdfreader.org/download-free-pdf-viewer" target="_blank" rel="noreferrer">SumatraPDF</a>。在首页「设备与纸张」选择纸型或自定义尺寸，按 100% 打印测试纸。量好横纵两条线，勾选确认，再扫描正面或导入扫描件。同一设备、同一尺寸只校准一次，正反面共用。先试印一张，再按批次顺序放回原卷，只打印批注。单面打印机请分正反两次进纸。</>:"在「打印与讲评」导出 PDF，或在屏幕上讲评。没有彩印设备也能核对、统计和归档。"}</li>
 </ol></div>
 <details><summary>电脑能扫描或打印，纸羽却连不上怎么办？</summary><p>先用厂商软件试扫或打印测试页，Windows 再检查驱动、NAPS2 的 TWAIN / WIA 来源和系统打印队列。仍无法直连时，先从厂商软件导出图片或 PDF，再用纸羽导入。批注 PDF 也可用系统打印。适配时可以把设备型号、系统版本和脱敏报错提供给 AI 或开发者，必要时向厂商索取 SDK。请勿上传密钥、学生卷或名单。</p></details></section>

<section className="wrap" id="plans"><h2>参考设备搭配</h2><p>仅分享使用经验。请先确认驱动、纸张尺寸和进纸方式与自己的作业相符。</p>
 <div className="plans">{plans.map(([tag,title,desc],i)=><article key={tag}><strong>{tag}</strong><h3>{title}</h3><p>{desc}</p></article>)}</div></section>
<div className="tint"><section className="wrap" id="feedback"><h2>向开源项目反馈问题</h2><p>目前处于开源试用阶段，暂不提供一对一远程安装。请用 GitHub 账号提交版本、设备型号、纸型和复现步骤。反馈公开可见，不要附上学生姓名、原卷、名单或密钥。</p><div className="actions"><a className="btn" href={repo+"/issues/new?template=bug.md"}>反馈软件问题</a><a className="btn light" href="./devices.html">设备实测与分享</a><a className="btn light" href={repo+"/issues/new?template=device.md"}>反馈设备适配问题</a></div></section></div>
 </main><footer className="wrap">纸羽 GradeDesk　·　AGPL-3.0　<a href={repo}>查看源代码</a></footer></>
}
import {createRoot} from "react-dom/client";createRoot(document.getElementById("root")!).render(<Home/>);
