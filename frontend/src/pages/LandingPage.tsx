/**
 * LandingPage — SurgicalAI public marketing homepage
 * Shown at "/" for unauthenticated users.
 * Pure CSS — no JS interactions, works on all devices.
 *
 * Stripe wiring notes (future):
 *  - Starter plan button: data-stripe-price-id="price_starter_monthly"
 *  - Pro plan button:     data-stripe-price-id="price_pro_monthly"
 *  - Hook: add onClick={() => stripeCheckout(priceId)} to .sai-pricing-cta buttons
 *  - Backend: POST /billing/create-checkout-session { priceId, userId }
 */
import { useEffect, useState } from 'react';
import LoginIcon from '@mui/icons-material/Login';
import { MultiAgentShowcase } from './MultiAgentShowcase';

const CSS = `
*{box-sizing:border-box;margin:0;padding:0}
:root{
  --bg:#ffffff;
  --bg2:#f6f7fb;
  --bg3:#eef0f7;
  --surface:#e8ebf5;
  --border:#e2e5ef;
  --border2:#d4d8e8;
  --accent:#6d5ce6;
  --accent2:#7c6af7;
  --green:#0fa876;
  --red:#dc2626;
  --amber:#d97706;
  --txt:#0e0e1a;
  --txt2:#4a4a6a;
  --txt3:#8888a8;
  --radius:12px;
  --font:'Inter',-apple-system,BlinkMacSystemFont,sans-serif;
  --e-bg:#0d0d17;
  --e-bg2:#111120;
  --e-bg3:#161628;
  --e-border:#ffffff10;
  --e-txt:#e0e0f0;
  --e-txt2:#7070a0;
  --e-txt3:#404060;
}
html{scroll-behavior:smooth}

/* NAV */
.sai-nav{
  position:fixed;top:0;left:0;right:0;z-index:100;
  display:flex;align-items:center;justify-content:space-between;
  padding:0 48px;height:64px;
  background:rgba(255,255,255,0.88);
  backdrop-filter:blur(16px);
  border-bottom:1px solid var(--border);
}
.sai-nav-logo{display:flex;align-items:center;gap:10px;font-size:18px;font-weight:700;letter-spacing:-0.3px;text-decoration:none;color:var(--txt)}
.sai-nav-logo svg{width:28px;height:28px}
.sai-nav-logo{flex-shrink:0}
.sai-nav-links{display:flex;gap:32px;list-style:none}
.sai-nav-links a{color:var(--txt2);text-decoration:none;font-size:14px;transition:color .2s}
.sai-nav-links a:hover{color:var(--txt)}
.sai-nav-cta{
  background:var(--accent);color:#fff;border:none;
  padding:9px 20px;border-radius:8px;font-size:14px;font-weight:600;
  cursor:pointer;text-decoration:none;transition:opacity .2s;
  display:inline-flex;align-items:center;gap:6px;
}
.sai-nav-cta:hover{opacity:.85}

/* HERO */
.sai-hero{
  min-height:100vh;
  display:flex;flex-direction:column;align-items:center;justify-content:center;
  padding:100px 24px 80px;
  text-align:center;
  position:relative;overflow:hidden;
  background:linear-gradient(180deg,#f0effe 0%,#ffffff 55%);
}
.sai-hero-glow{
  position:absolute;top:-100px;left:50%;transform:translateX(-50%);
  width:900px;height:600px;
  background:radial-gradient(ellipse at center,rgba(124,106,247,.13) 0%,transparent 65%);
  pointer-events:none;
}
.sai-hero-badge{
  display:inline-flex;align-items:center;gap:8px;
  background:rgba(109,92,230,.1);border:1px solid rgba(109,92,230,.25);
  border-radius:999px;padding:6px 16px;font-size:12px;font-weight:600;
  color:var(--accent);letter-spacing:.5px;text-transform:uppercase;margin-bottom:28px;
}
.sai-hero-badge-dot{width:6px;height:6px;border-radius:50%;background:var(--accent);animation:sai-pulse 2s infinite}
@keyframes sai-pulse{0%,100%{opacity:1}50%{opacity:.4}}
.sai-h1{
  font-size:clamp(40px,6vw,80px);font-weight:800;letter-spacing:-2px;line-height:1.05;
  max-width:900px;margin-bottom:24px;color:var(--txt);
}
.sai-h1 span{
  background:linear-gradient(135deg,#6d5ce6,#7c6af7,#0fa876);
  -webkit-background-clip:text;-webkit-text-fill-color:transparent;background-clip:text;
}
.sai-hero-sub{font-size:clamp(16px,2vw,20px);color:var(--txt2);max-width:560px;margin:0 auto 48px;line-height:1.7}
.sai-hero-actions{display:flex;gap:16px;justify-content:center;flex-wrap:wrap;margin-bottom:64px}
.sai-btn-primary{
  background:var(--accent);color:#fff;padding:14px 32px;border-radius:10px;
  font-size:15px;font-weight:700;text-decoration:none;transition:transform .2s,opacity .2s;
  display:inline-flex;align-items:center;gap:8px;
}
.sai-btn-primary:hover{opacity:.9;transform:translateY(-1px)}
.sai-btn-secondary{
  background:#fff;color:var(--txt);padding:14px 32px;border-radius:10px;
  font-size:15px;font-weight:600;text-decoration:none;border:1.5px solid var(--border2);
  transition:border-color .2s,background .2s;
}
.sai-btn-secondary:hover{border-color:var(--accent2);background:rgba(109,92,230,.04)}

/* MOCKUP */
.sai-hero-mockup{
  width:100%;max-width:1100px;margin:0 auto;
  background:var(--e-bg2);border:1px solid rgba(255,255,255,.1);border-radius:16px;
  overflow:hidden;
  box-shadow:0 4px 6px rgba(0,0,0,.06),0 12px 40px rgba(0,0,0,.12),0 40px 100px rgba(109,92,230,.15),0 0 0 1px rgba(255,255,255,.08);
}
.sai-mockup-titlebar{
  height:40px;background:var(--e-bg3);border-bottom:1px solid var(--e-border);
  display:flex;align-items:center;padding:0 16px;gap:8px;
}
.sai-dot{width:12px;height:12px;border-radius:50%}
.sai-dot-r{background:#ff5f57}.sai-dot-y{background:#febc2e}.sai-dot-g{background:#28c840}
.sai-titlebar-text{margin-left:12px;font-size:12px;color:var(--e-txt2);font-weight:500}
.sai-mockup-body{display:grid;grid-template-columns:220px 1fr 300px;min-height:500px}
.sai-mock-sidebar{background:var(--e-bg3);border-right:1px solid var(--e-border);padding:16px 0}
.sai-sidebar-section{padding:8px 16px;font-size:10px;font-weight:700;letter-spacing:.8px;text-transform:uppercase;color:var(--e-txt3);margin-bottom:4px}
.sai-mock-file{display:flex;align-items:center;gap:8px;padding:6px 16px;font-size:12px;color:var(--e-txt2)}
.sai-mock-file.active{background:rgba(124,106,247,.1);color:var(--e-txt)}
.sai-mock-file.active .sai-file-icon{opacity:1;color:#a78bfa}
.sai-file-icon{width:14px;height:14px;opacity:.5;flex-shrink:0}
.sai-mock-editor{background:var(--e-bg2);position:relative;overflow:hidden;display:flex;flex-direction:column}
.sai-editor-tabs{height:36px;background:var(--e-bg3);border-bottom:1px solid var(--e-border);display:flex;align-items:flex-end;padding:0 12px}
.sai-mock-tab{font-size:12px;padding:6px 14px;color:var(--e-txt3);border-radius:6px 6px 0 0;border:1px solid transparent;border-bottom:none}
.sai-mock-tab.active{background:var(--e-bg2);color:var(--e-txt);border-color:var(--e-border);border-bottom-color:var(--e-bg2)}
.sai-mock-code{flex:1;padding:16px;font-family:'Fira Code','Cascadia Code',monospace;font-size:12px;line-height:1.7;overflow:hidden}
.sai-line{display:flex;gap:12px;min-height:20px}
.sai-ln{color:var(--e-txt3);width:24px;text-align:right;flex-shrink:0;user-select:none;font-size:11px}
.sai-ct{white-space:pre;color:var(--e-txt)}
.sai-kw{color:#a78bfa}.sai-fn{color:#60a5fa}.sai-str{color:#34d399}.sai-cm{color:#4b6080}.sai-ty{color:#fbbf24}.sai-op{color:#7090b0}
.sai-line.del{background:rgba(248,113,113,.08);border-left:2px solid rgba(248,113,113,.4)}
.sai-line.add{background:rgba(15,168,118,.08);border-left:2px solid rgba(15,168,118,.4)}
.sai-line.del .sai-ct{color:rgba(248,113,113,.85)}
.sai-line.add .sai-ct{color:rgba(52,211,153,.9)}
@keyframes sai-fade-in{from{opacity:0;transform:translateX(-6px)}to{opacity:1;transform:none}}
.sai-line.del{animation:sai-fade-in .4s ease both}
.sai-line.add{animation:sai-fade-in .4s ease .25s both}
.sai-mock-panel{background:var(--e-bg3);border-left:1px solid var(--e-border);display:flex;flex-direction:column}
.sai-mobile-strip{display:none;flex-direction:column;border-top:1px solid var(--e-border);background:var(--e-bg3);padding:12px 14px;gap:8px}
.sai-mobile-strip-row{display:flex;align-items:flex-start;gap:8px}
.sai-mobile-strip-icon{flex-shrink:0;width:20px;text-align:center;font-size:13px;margin-top:1px}
.sai-mobile-strip-label{font-weight:600;color:var(--e-txt);font-size:11px;display:block;margin-bottom:1px}
.sai-mobile-strip-text{color:var(--e-txt2);font-size:11px;line-height:1.4}
@keyframes sai-strip-in{from{opacity:0;transform:translateY(4px)}to{opacity:1;transform:none}}
.sai-mobile-strip-row:nth-child(1){animation:sai-strip-in .4s ease .1s both}
.sai-mobile-strip-row:nth-child(2){animation:sai-strip-in .4s ease .5s both}
.sai-mobile-strip-row:nth-child(3){animation:sai-strip-in .4s ease .9s both}
.sai-panel-header{height:36px;border-bottom:1px solid var(--e-border);display:flex;align-items:center;padding:0 14px;gap:8px;font-size:12px;font-weight:600;color:var(--e-txt2)}
.sai-panel-badge{font-size:10px;padding:2px 8px;border-radius:999px;font-weight:700;letter-spacing:.3px}
.sai-badge-arch{background:rgba(124,106,247,.25);color:#a78bfa}
.sai-badge-surg{background:rgba(15,168,118,.2);color:#34d399}
.sai-mock-messages{flex:1;padding:12px;overflow:hidden;display:flex;flex-direction:column;gap:10px}
.sai-msg{font-size:12px;line-height:1.5;padding:10px 12px;border-radius:10px;max-width:100%}
.sai-msg-user{background:rgba(124,106,247,.15);border:1px solid rgba(124,106,247,.25);color:var(--e-txt);align-self:flex-end}
.sai-msg-arch{background:rgba(255,255,255,.04);border:1px solid var(--e-border);color:var(--e-txt2)}
.sai-msg-step{display:flex;align-items:flex-start;gap:8px;padding:8px 10px;background:rgba(15,168,118,.07);border:1px solid rgba(15,168,118,.2);border-radius:8px}
.sai-step-icon{font-size:14px;margin-top:1px;flex-shrink:0}
.sai-step-text{font-size:11px;color:var(--e-txt2)}
.sai-step-label{font-size:10px;font-weight:700;text-transform:uppercase;letter-spacing:.5px;color:#34d399;display:block;margin-bottom:2px}
@keyframes sai-blink{0%,100%{opacity:1}50%{opacity:0}}
.sai-cursor-blink{display:inline-block;width:2px;height:13px;background:#a78bfa;vertical-align:middle;animation:sai-blink 1s step-end infinite}
.sai-mock-input-bar{padding:10px 12px;border-top:1px solid var(--e-border);display:flex;gap:8px;align-items:center}
.sai-mock-input{flex:1;background:rgba(255,255,255,.06);border:1px solid var(--e-border);border-radius:7px;padding:7px 10px;font-size:11px;color:var(--e-txt3);font-family:inherit}
@keyframes sai-type-in{from{clip-path:inset(0 100% 0 0)}to{clip-path:inset(0 0% 0 0)}}
.sai-typed{animation:sai-type-in 1.2s steps(30) 1s both}
.sai-typed2{animation:sai-type-in 1s steps(25) 2.5s both}
.sai-typed3{animation:sai-type-in .8s steps(20) 4s both}

/* SECTION SHARED */
.sai-section{padding:100px 24px}
.sai-container{max-width:1100px;margin:0 auto}
.sai-section-label{font-size:12px;font-weight:700;text-transform:uppercase;letter-spacing:1px;color:var(--accent);margin-bottom:16px}
.sai-section-title{font-size:clamp(28px,4vw,48px);font-weight:800;letter-spacing:-1px;line-height:1.1;margin-bottom:20px;color:var(--txt)}
.sai-section-sub{font-size:16px;color:var(--txt2);max-width:560px;line-height:1.7}

/* STATS */
.sai-stats-strip{
  display:grid;grid-template-columns:repeat(4,1fr);gap:0;
  border:1.5px solid var(--border2);border-radius:16px;overflow:hidden;
  background:#fff;box-shadow:0 2px 12px rgba(0,0,0,.05);
}
.sai-stat{padding:36px 28px;text-align:center;border-right:1px solid var(--border)}
.sai-stat:last-child{border-right:none}
.sai-stat-num{font-size:42px;font-weight:800;letter-spacing:-2px;color:var(--txt);line-height:1}
.sai-stat-num span{color:var(--accent)}
.sai-stat-label{font-size:13px;color:var(--txt2);margin-top:8px}

/* PIPELINE */
.sai-pipeline-grid{display:grid;grid-template-columns:1fr 1fr;gap:60px;align-items:center}
.sai-pipeline-steps{display:flex;flex-direction:column;gap:0}
.sai-pipe-step{display:flex;gap:20px;padding:24px 0;border-bottom:1px solid var(--border)}
.sai-pipe-step:last-child{border-bottom:none}
.sai-pipe-step-num{
  width:36px;height:36px;border-radius:10px;flex-shrink:0;margin-top:2px;
  background:rgba(109,92,230,.1);border:1.5px solid rgba(109,92,230,.25);
  display:flex;align-items:center;justify-content:center;
  font-size:13px;font-weight:800;color:var(--accent);
}
.sai-pipe-step h3{font-size:16px;font-weight:700;margin-bottom:6px;color:var(--txt)}
.sai-pipe-step p{font-size:14px;color:var(--txt2);line-height:1.6}
.sai-pipe-tag{display:inline-block;font-size:10px;font-weight:700;letter-spacing:.4px;text-transform:uppercase;padding:3px 8px;border-radius:5px;margin-top:8px}
.sai-tag-arch{background:rgba(109,92,230,.1);color:var(--accent)}
.sai-tag-surg{background:rgba(15,168,118,.1);color:var(--green)}
.sai-tag-qa{background:rgba(217,119,6,.1);color:var(--amber)}
.sai-pipeline-visual{position:relative}
.sai-pipe-card{
  background:#fff;border:1.5px solid var(--border2);border-radius:14px;
  padding:20px;margin-bottom:12px;position:relative;overflow:hidden;
  box-shadow:0 2px 8px rgba(0,0,0,.04);
}
.sai-pipe-card::before{content:'';position:absolute;left:0;top:0;bottom:0;width:3px;background:linear-gradient(to bottom,var(--accent),var(--green))}
.sai-pipe-card-label{font-size:10px;font-weight:700;letter-spacing:.6px;text-transform:uppercase;color:var(--txt3);margin-bottom:8px}
.sai-pipe-card-title{font-size:14px;font-weight:700;color:var(--txt);margin-bottom:4px}
.sai-pipe-card-desc{font-size:12px;color:var(--txt2);line-height:1.5}
.sai-pipe-connector{width:2px;height:16px;background:linear-gradient(to bottom,var(--accent),var(--green));margin:0 auto;opacity:.3}

/* FEATURES */
.sai-features-grid{
  display:grid;grid-template-columns:repeat(3,1fr);gap:1px;
  background:var(--border);border-radius:16px;overflow:hidden;border:1.5px solid var(--border2);
}
.sai-feat-card{background:#fff;padding:32px 28px;transition:background .2s}
.sai-feat-card:hover{background:var(--bg2)}
.sai-feat-icon{
  width:44px;height:44px;border-radius:12px;
  background:rgba(109,92,230,.08);border:1.5px solid rgba(109,92,230,.18);
  display:flex;align-items:center;justify-content:center;
  font-size:20px;margin-bottom:18px;
}
.sai-feat-card h3{font-size:16px;font-weight:700;margin-bottom:8px;color:var(--txt)}
.sai-feat-card p{font-size:14px;color:var(--txt2);line-height:1.6}

/* DIFF */
.sai-diff-section{background:var(--e-bg2);border-radius:16px;border:1px solid rgba(255,255,255,.08);overflow:hidden;box-shadow:0 8px 32px rgba(0,0,0,.12)}
.sai-diff-header{padding:14px 20px;background:var(--e-bg3);border-bottom:1px solid var(--e-border);display:flex;align-items:center;gap:12px;font-size:13px;font-weight:600}
.sai-diff-filename{color:var(--e-txt);font-family:monospace}
.sai-diff-badge{font-size:11px;padding:3px 10px;border-radius:6px;font-weight:700}
.sai-diff-badge.surg{background:rgba(15,168,118,.15);color:#34d399}
.sai-diff-body{padding:20px;font-family:'Fira Code',monospace;font-size:13px;line-height:1.8}
.sai-diff-line{display:flex;gap:14px;padding:1px 8px;border-radius:4px}
.sai-diff-line.minus{background:rgba(248,113,113,.08)}
.sai-diff-line.plus{background:rgba(15,168,118,.08)}
.sai-diff-sign{width:16px;flex-shrink:0;font-weight:700}
.sai-diff-sign.m{color:#f87171}.sai-diff-sign.p{color:#34d399}.sai-diff-sign.n{color:var(--e-txt3)}
.sai-diff-code{color:var(--e-txt)}
.sai-diff-line.minus .sai-diff-code{color:rgba(248,113,113,.85)}
.sai-diff-line.plus .sai-diff-code{color:rgba(52,211,153,.9)}
.sai-diff-line.anim{opacity:0;transform:translateX(-10px);transition:opacity .45s ease,transform .45s ease}
.sai-diff-line.anim.visible{opacity:1;transform:none}
.sai-diff-line.anim:nth-child(1){transition-delay:.1s}
.sai-diff-line.anim:nth-child(2){transition-delay:.2s}
.sai-diff-line.anim:nth-child(3){transition-delay:.4s}
.sai-diff-line.anim:nth-child(4){transition-delay:.55s}
.sai-diff-line.anim:nth-child(5){transition-delay:.7s}
.sai-diff-line.anim:nth-child(6){transition-delay:.95s}
.sai-diff-line.anim:nth-child(7){transition-delay:1.1s}
.sai-diff-line.anim:nth-child(8){transition-delay:1.25s}
.sai-diff-line.anim:nth-child(9){transition-delay:1.4s}
.sai-diff-cursor{display:inline-block;width:7px;height:14px;background:#a78bfa;vertical-align:middle;margin-left:2px;border-radius:1px;animation:sai-diff-blink 1s step-end infinite}
@keyframes sai-diff-blink{0%,100%{opacity:1}50%{opacity:0}}

/* INTEGRATIONS */
.sai-integ-grid{display:grid;grid-template-columns:1fr 1fr;gap:64px;align-items:center}
.sai-integ-grid.reverse{direction:rtl}
.sai-integ-grid.reverse > *{direction:ltr}
.sai-integ-mockup{
  background:var(--e-bg2);border:1px solid rgba(255,255,255,.08);
  border-radius:16px;overflow:hidden;
  box-shadow:0 8px 40px rgba(0,0,0,.14),0 0 0 1px rgba(255,255,255,.05);
}
.sai-integ-titlebar{
  height:38px;background:var(--e-bg3);border-bottom:1px solid var(--e-border);
  display:flex;align-items:center;padding:0 14px;gap:8px;
}
.sai-integ-tbtitle{margin-left:8px;font-size:12px;color:var(--e-txt2);font-weight:600}
.sai-integ-body{padding:14px;display:flex;flex-direction:column;gap:6px}
.sai-integ-row{
  display:flex;align-items:center;gap:10px;
  padding:9px 12px;background:rgba(255,255,255,.03);
  border:1px solid var(--e-border);border-radius:9px;
  font-size:12px;color:var(--e-txt2);
}
.sai-integ-row.active{background:rgba(124,106,247,.07);border-color:rgba(124,106,247,.2);color:var(--e-txt)}
.sai-integ-dot{width:7px;height:7px;border-radius:50%;flex-shrink:0}
.sai-integ-dot.green{background:#34d399}
.sai-integ-dot.purple{background:#a78bfa}
.sai-integ-dot.gray{background:#404060}
.sai-integ-dot.blue{background:#60a5fa}
.sai-integ-dot.amber{background:#fbbf24}
.sai-integ-meta{font-size:10px;color:var(--e-txt3);margin-left:auto;white-space:nowrap}
.sai-integ-badge-sm{font-size:10px;padding:2px 7px;border-radius:5px;font-weight:700;margin-left:auto;white-space:nowrap}
.sai-integ-badge-sm.merged{background:rgba(124,106,247,.2);color:#a78bfa}
.sai-integ-badge-sm.open{background:rgba(15,168,118,.15);color:#34d399}
.sai-integ-badge-sm.review{background:rgba(251,191,36,.15);color:#fbbf24}
.sai-integ-badge-sm.inprog{background:rgba(96,165,250,.15);color:#60a5fa}
.sai-integ-badge-sm.done{background:rgba(15,168,118,.15);color:#34d399}
.sai-integ-badge-sm.todo{background:rgba(255,255,255,.06);color:#7070a0}
.sai-integ-badge-sm.cancelled{background:rgba(248,113,113,.1);color:#f87171}
.sai-integ-badge-sm.ready{background:rgba(15,168,118,.15);color:#34d399}
.sai-integ-badge-sm.building{background:rgba(251,191,36,.15);color:#fbbf24}
.sai-integ-badge-sm.error{background:rgba(248,113,113,.12);color:#f87171}
.sai-integ-badge-sm.success{background:rgba(15,168,118,.15);color:#34d399}
.sai-integ-badge-sm.deploying{background:rgba(251,191,36,.15);color:#fbbf24}
.sai-integ-badge-sm.crashed{background:rgba(248,113,113,.12);color:#f87171}
.sai-integ-dot.red{background:#f87171}
.sai-integ-dot.yellow{background:#fbbf24}
.sai-integ-section-divider{height:1px;background:var(--e-border);margin:4px 0}
.sai-integ-section-label{font-size:10px;font-weight:700;letter-spacing:.6px;text-transform:uppercase;color:var(--e-txt3);padding:4px 12px 0}
.sai-integ-bullets{display:flex;flex-direction:column;gap:16px;margin-top:32px}
.sai-integ-bullet{display:flex;align-items:flex-start;gap:14px}
.sai-integ-bullet-icon{
  width:36px;height:36px;border-radius:10px;flex-shrink:0;
  display:flex;align-items:center;justify-content:center;font-size:16px;
  background:rgba(109,92,230,.08);border:1.5px solid rgba(109,92,230,.15);
}
.sai-integ-bullet h4{font-size:15px;font-weight:700;margin-bottom:4px;color:var(--txt)}
.sai-integ-bullet p{font-size:14px;color:var(--txt2);line-height:1.5}
.sai-integ-logo-badge{
  display:inline-flex;align-items:center;gap:8px;
  background:var(--bg3);border:1.5px solid var(--border2);
  border-radius:999px;padding:6px 16px 6px 10px;
  font-size:13px;font-weight:700;color:var(--txt);
  margin-bottom:20px;
}

/* QA SHOWCASE */
.sai-qa-section{padding:100px 24px;background:#f4f3ff;position:relative;overflow:hidden}
.sai-qa-section::before{content:'';position:absolute;top:0;left:0;right:0;bottom:0;background:radial-gradient(ellipse 55% 60% at 80% 40%,rgba(109,92,230,.07) 0%,transparent 70%);pointer-events:none}
.sai-qa-section::after{content:'';position:absolute;top:0;left:0;right:0;bottom:0;background:radial-gradient(ellipse 40% 40% at 15% 90%,rgba(10,168,118,.06) 0%,transparent 65%);pointer-events:none}
.sai-qa-wrap{max-width:1100px;margin:0 auto;position:relative;z-index:1}
.sai-qa-head{text-align:center;margin-bottom:72px}
.sai-qa-pill{display:inline-flex;align-items:center;gap:6px;background:rgba(109,92,230,.1);border:1px solid rgba(109,92,230,.3);color:#6d5ce6;font-size:12px;font-weight:700;letter-spacing:.08em;text-transform:uppercase;padding:6px 16px;border-radius:100px;margin-bottom:24px}
.sai-qa-pill-dot{width:6px;height:6px;border-radius:50%;background:#6d5ce6;animation:qaPulse 2s ease-in-out infinite}
@keyframes qaPulse{0%,100%{opacity:1}50%{opacity:.35}}
.sai-qa-h2{font-size:clamp(36px,5vw,58px);font-weight:800;letter-spacing:-1.5px;line-height:1.08;color:#0f0d1a;margin:0 0 20px}
.sai-qa-h2 .grad{background:linear-gradient(135deg,#6d5ce6 0%,#0aa876 100%);-webkit-background-clip:text;-webkit-text-fill-color:transparent;background-clip:text}
.sai-qa-sub{font-size:18px;color:#4b4768;max-width:580px;margin:0 auto;line-height:1.65}
.sai-qa-body{display:grid;grid-template-columns:380px 1fr;gap:56px;align-items:start;margin-bottom:72px}
.sai-qa-steps{display:flex;flex-direction:column}
.sai-qa-step{display:flex;gap:16px;padding:20px 0;position:relative;transition:opacity .3s}
.sai-qa-step-num{width:38px;height:38px;border-radius:50%;flex-shrink:0;display:flex;align-items:center;justify-content:center;font-size:12px;font-weight:800;letter-spacing:.03em;border:1px solid rgba(109,92,230,.35);background:#fff;color:#6d5ce6;box-shadow:0 2px 8px rgba(109,92,230,.12);transition:all .3s}
.sai-qa-step.is-pass .sai-qa-step-num{border-color:rgba(10,168,118,.4);background:#fff;color:#0aa876;font-size:16px;box-shadow:0 2px 8px rgba(10,168,118,.15)}
.sai-qa-step-text strong{display:block;color:#0f0d1a;font-size:15px;margin-bottom:5px;font-weight:600}
.sai-qa-step-text p{color:#4b4768;font-size:13.5px;margin:0;line-height:1.55}
.sai-qa-step-text code{background:rgba(109,92,230,.1);color:#6d5ce6;padding:2px 6px;border-radius:4px;font-family:'JetBrains Mono',monospace;font-size:11.5px;border:1px solid rgba(109,92,230,.2)}
.sai-qa-connector{width:1px;height:20px;background:linear-gradient(to bottom,rgba(109,92,230,.3),rgba(109,92,230,.1));margin-left:18px}
.sai-qa-step.qa-step-active .sai-qa-step-num{background:linear-gradient(135deg,#6d5ce6,#8b76f0);color:#fff;border-color:#6d5ce6;box-shadow:0 0 0 3px rgba(109,92,230,.18),0 2px 10px rgba(109,92,230,.35);transform:scale(1.08)}
.sai-qa-step.qa-step-done .sai-qa-step-num{background:linear-gradient(135deg,#0aa876,#34d399);color:#fff;border-color:#0aa876;box-shadow:0 0 0 3px rgba(10,168,118,.18),0 2px 10px rgba(10,168,118,.28)}
.sai-qa-terminal{background:#1a1333;border:1px solid rgba(109,92,230,.25);border-radius:14px;overflow:hidden;box-shadow:0 24px 64px rgba(109,92,230,.18),0 4px 16px rgba(0,0,0,.12),0 0 0 1px rgba(109,92,230,.08)}
.sai-term-bar{height:38px;background:#120d24;border-bottom:1px solid rgba(255,255,255,.06);display:flex;align-items:center;padding:0 14px;gap:7px}
.sai-term-btn{width:12px;height:12px;border-radius:50%;flex-shrink:0}
.sai-term-btn.r{background:#ff5f57}.sai-term-btn.y{background:#febc2e}.sai-term-btn.g{background:#28c840}
.sai-term-title{margin-left:10px;font-size:12px;color:rgba(255,255,255,.3);font-weight:500;font-family:'JetBrains Mono',monospace}
.sai-term-body{padding:18px 20px;min-height:320px;max-height:400px;overflow-y:auto;display:flex;flex-direction:column;gap:3px;font-family:'JetBrains Mono','Fira Code',monospace;font-size:12.5px;line-height:1.6}
.sai-tl{display:block;white-space:pre-wrap;word-break:break-all}
.sai-tl.cmd{color:#a78bfa;font-weight:600}
.sai-tl.ok{color:#34d399}
.sai-tl.err{color:#f87171}
.sai-tl.warn{color:#fbbf24}
.sai-tl.info{color:#60a5fa}
.sai-tl.dim{color:rgba(255,255,255,.45)}
.sai-tl.blank{height:6px}
.sai-tl.divider{height:1px;background:rgba(255,255,255,.08);margin:4px 0}
.sai-score-fail{display:inline-flex;align-items:center;gap:5px;background:rgba(248,113,113,.15);border:1px solid rgba(248,113,113,.3);color:#f87171;padding:2px 10px;border-radius:6px;font-size:11.5px;font-weight:700}
.sai-score-pass{display:inline-flex;align-items:center;gap:5px;background:rgba(52,211,153,.12);border:1px solid rgba(52,211,153,.3);color:#34d399;padding:3px 12px;border-radius:6px;font-size:12px;font-weight:700;animation:passGlow 1.8s ease-in-out infinite}
@keyframes passGlow{0%,100%{box-shadow:0 0 0 0 rgba(52,211,153,0)}50%{box-shadow:0 0 12px 3px rgba(52,211,153,.25)}}
.qa-cursor{display:inline-block;width:7px;height:13px;background:#a78bfa;vertical-align:middle;margin-left:1px;animation:qaBlinkCursor .7s step-end infinite}
@keyframes qaBlinkCursor{0%,100%{opacity:1}50%{opacity:0}}
.sai-qa-stats{display:grid;grid-template-columns:repeat(4,1fr);gap:0;border-top:1px solid rgba(109,92,230,.15);padding-top:56px}
.sai-qa-stat{text-align:center;padding:0 16px;position:relative}
.sai-qa-stat+.sai-qa-stat::before{content:'';position:absolute;left:0;top:25%;height:50%;width:1px;background:rgba(109,92,230,.15)}
.sai-qa-stat-n{display:block;font-size:52px;font-weight:800;letter-spacing:-2px;background:linear-gradient(135deg,#6d5ce6 0%,#0aa876 100%);-webkit-background-clip:text;-webkit-text-fill-color:transparent;background-clip:text;line-height:1;margin-bottom:10px}
.sai-qa-stat-l{font-size:13.5px;color:#4b4768;line-height:1.4}
@media(max-width:900px){.sai-qa-body{grid-template-columns:1fr}.sai-qa-stats{grid-template-columns:repeat(2,1fr);gap:32px}.sai-qa-stat+.sai-qa-stat::before{display:none}}

/* COMPARE */
.sai-compare-grid{display:grid;grid-template-columns:1fr 1fr;gap:32px}
.sai-compare-card{background:#fff;border:1.5px solid var(--border2);border-radius:16px;overflow:hidden;box-shadow:0 2px 12px rgba(0,0,0,.04)}
.sai-compare-card.ours{border-color:rgba(109,92,230,.4);box-shadow:0 4px 24px rgba(109,92,230,.12)}
.sai-compare-header{padding:16px 24px;background:var(--bg2);border-bottom:1px solid var(--border);display:flex;align-items:center;gap:10px}
.sai-compare-header h3{font-size:15px;font-weight:700;color:var(--txt)}
.sai-compare-logo{font-size:12px;padding:3px 10px;border-radius:6px;font-weight:700;background:var(--bg3);color:var(--txt2)}
.sai-compare-logo.ours{background:rgba(109,92,230,.12);color:var(--accent)}
.sai-compare-list{padding:20px 24px;display:flex;flex-direction:column;gap:12px}
.sai-compare-item{display:flex;align-items:flex-start;gap:12px;font-size:14px}
.sai-compare-item .chk{font-size:16px;flex-shrink:0;margin-top:1px}
.chk.yes{color:var(--green)}.chk.no{color:var(--red)}.chk.partial{color:var(--amber)}
.sai-compare-item p{color:var(--txt2);line-height:1.5}
.sai-compare-item strong{color:var(--txt)}

/* TASKS */
.sai-tasks-section{padding:100px 24px;background:linear-gradient(180deg,#f0fdf7 0%,#ffffff 50%,#f6f7fb 100%);position:relative;overflow:hidden}
.sai-tasks-section::before{content:'';position:absolute;top:0;left:0;right:0;bottom:0;background:radial-gradient(ellipse 50% 55% at 20% 30%,rgba(15,168,118,.06) 0%,transparent 65%);pointer-events:none}
.sai-tasks-section::after{content:'';position:absolute;top:0;left:0;right:0;bottom:0;background:radial-gradient(ellipse 45% 50% at 85% 80%,rgba(109,92,230,.05) 0%,transparent 60%);pointer-events:none}
.sai-tasks-wrap{max-width:1100px;margin:0 auto;position:relative;z-index:1}
.sai-tasks-head{margin-bottom:56px}
.sai-tasks-pill{display:inline-flex;align-items:center;gap:6px;background:rgba(15,168,118,.1);border:1px solid rgba(15,168,118,.3);color:#0aa876;font-size:12px;font-weight:700;letter-spacing:.08em;text-transform:uppercase;padding:6px 16px;border-radius:100px;margin-bottom:24px}
.sai-tasks-pill-dot{width:6px;height:6px;border-radius:50%;background:#0aa876;animation:sai-pulse 2s ease-in-out infinite}
.sai-tasks-grid{display:grid;grid-template-columns:1fr 1fr;gap:64px;align-items:center}
.sai-tasks-mockup{background:var(--e-bg2);border:1px solid rgba(255,255,255,.08);border-radius:16px;overflow:hidden;box-shadow:0 8px 40px rgba(0,0,0,.14),0 0 0 1px rgba(255,255,255,.05)}
.sai-tasks-titlebar{height:38px;background:var(--e-bg3);border-bottom:1px solid var(--e-border);display:flex;align-items:center;padding:0 14px;gap:8px}
.sai-tasks-tbtitle{margin-left:8px;font-size:12px;color:var(--e-txt2);font-weight:600}
.sai-tasks-prompt-bar{padding:14px 16px;border-bottom:1px solid var(--e-border);display:flex;align-items:center;gap:10px}
.sai-tasks-prompt-icon{width:28px;height:28px;border-radius:8px;background:linear-gradient(135deg,rgba(109,92,230,.3),rgba(15,168,118,.3));display:flex;align-items:center;justify-content:center;font-size:13px;flex-shrink:0}
.sai-tasks-prompt-text{flex:1;font-size:12px;color:var(--e-txt);font-family:'JetBrains Mono','Fira Code',monospace;min-height:16px}
.sai-tasks-prompt-cursor{display:inline-block;width:1px;height:14px;background:var(--e-txt);vertical-align:middle;margin-left:1px;animation:sai-blink 1s step-end infinite}
.sai-tasks-body{padding:12px 14px;display:flex;flex-direction:column;gap:8px;min-height:280px}
.sai-tasks-gen-label{font-size:10px;font-weight:700;letter-spacing:.6px;text-transform:uppercase;color:var(--e-txt3);padding:4px 0 2px;display:flex;align-items:center;gap:8px}
.sai-tasks-gen-line{flex:1;height:1px;background:var(--e-border)}
.sai-task-item{display:flex;align-items:center;gap:10px;padding:10px 12px;background:rgba(255,255,255,.03);border:1px solid var(--e-border);border-radius:9px;font-size:12px;color:var(--e-txt2);opacity:0;transform:translateY(8px);transition:opacity .4s ease,transform .4s ease,border-color .3s,background .3s}
.sai-task-item.visible{opacity:1;transform:none}
.sai-task-item.highlight{border-color:rgba(15,168,118,.3);background:rgba(15,168,118,.06)}
.sai-task-checkbox{width:16px;height:16px;border-radius:5px;border:1.5px solid var(--e-txt3);flex-shrink:0;display:flex;align-items:center;justify-content:center;transition:all .3s}
.sai-task-checkbox.checked{border-color:#34d399;background:linear-gradient(135deg,#0aa876,#34d399)}
.sai-task-checkbox.checked::after{content:'\\2713';color:#fff;font-size:10px;font-weight:700}
.sai-task-text{flex:1;color:var(--e-txt2);transition:color .3s}
.sai-task-item.highlight .sai-task-text{color:var(--e-txt)}
.sai-task-priority{font-size:9px;padding:2px 7px;border-radius:4px;font-weight:700;letter-spacing:.3px;text-transform:uppercase;flex-shrink:0}
.sai-task-priority.high{background:rgba(248,113,113,.15);color:#fca5a5}
.sai-task-priority.med{background:rgba(251,191,36,.12);color:#fbbf24}
.sai-task-priority.low{background:rgba(96,165,250,.12);color:#60a5fa}
.sai-task-status-badge{font-size:10px;padding:2px 7px;border-radius:5px;font-weight:700;flex-shrink:0}
.sai-task-status-badge.generated{background:rgba(124,106,247,.15);color:#a78bfa}
.sai-tasks-summary{display:flex;align-items:center;gap:8px;padding:10px 14px;border-top:1px solid var(--e-border);font-size:11px;color:var(--e-txt2);opacity:0;transition:opacity .5s ease}
.sai-tasks-summary.visible{opacity:1}
.sai-tasks-summary-badge{display:inline-flex;align-items:center;gap:5px;background:linear-gradient(135deg,rgba(109,92,230,.25),rgba(15,168,118,.2));border:1px solid rgba(52,211,153,.35);color:#34d399;padding:3px 10px;border-radius:5px;font-size:11px;font-weight:700}
.sai-tasks-bullets{display:flex;flex-direction:column;gap:16px;margin-top:32px}
.sai-tasks-bullet{display:flex;align-items:flex-start;gap:14px}
.sai-tasks-bullet-icon{width:36px;height:36px;border-radius:10px;flex-shrink:0;display:flex;align-items:center;justify-content:center;font-size:16px;background:rgba(15,168,118,.08);border:1.5px solid rgba(15,168,118,.18)}
.sai-tasks-bullet h4{font-size:15px;font-weight:700;margin-bottom:4px;color:var(--txt)}
.sai-tasks-bullet p{font-size:14px;color:var(--txt2);line-height:1.5}
@media(max-width:900px){.sai-tasks-grid{grid-template-columns:1fr;gap:40px}}

/* PRICING */
.sai-pricing-grid{display:grid;grid-template-columns:1fr 1fr;gap:24px;max-width:860px;margin:0 auto}
.sai-pricing-card{background:#fff;border:1.5px solid var(--border2);border-radius:20px;overflow:hidden;transition:transform .2s;box-shadow:0 2px 12px rgba(0,0,0,.04)}
.sai-pricing-card.featured{border-color:rgba(109,92,230,.4);box-shadow:0 8px 40px rgba(109,92,230,.14);transform:translateY(-4px)}
.sai-pricing-top{padding:32px 32px 24px}
.sai-pricing-popular{font-size:11px;font-weight:800;letter-spacing:.4px;text-transform:uppercase;padding:4px 12px;background:rgba(109,92,230,.12);color:var(--accent);border-radius:999px;display:inline-block;margin-bottom:16px}
.sai-pricing-tier{font-size:11px;font-weight:800;letter-spacing:.8px;text-transform:uppercase;margin-bottom:12px;color:var(--txt2)}
.sai-pricing-price{font-size:52px;font-weight:800;letter-spacing:-2px;color:var(--txt);line-height:1;margin-bottom:6px;display:flex;align-items:flex-start;gap:2px}
.sai-pricing-price sup{font-size:22px;vertical-align:top;margin-top:12px;font-weight:700}
.sai-pricing-price sub{font-size:14px;font-weight:500;color:var(--txt2);letter-spacing:0;align-self:flex-end;margin-bottom:8px}
.sai-pricing-desc{font-size:14px;color:var(--txt2);margin-bottom:20px;line-height:1.6}
.sai-pricing-model{display:inline-flex;align-items:center;gap:6px;font-size:12px;font-weight:600;padding:5px 12px;border-radius:7px;margin-bottom:4px}
.sai-pricing-model.sonnet{background:rgba(96,165,250,.1);color:#60a5fa;border:1px solid rgba(96,165,250,.2)}
.sai-pricing-model.opus{background:rgba(109,92,230,.1);color:var(--accent);border:1px solid rgba(109,92,230,.2)}
.sai-pricing-divider{height:1px;background:var(--border);margin:0}
.sai-pricing-features{padding:24px 32px 32px;display:flex;flex-direction:column;gap:11px}
.sai-pricing-feature{display:flex;align-items:flex-start;gap:10px;font-size:14px}
.sai-pricing-feature .ck{color:var(--green);flex-shrink:0;margin-top:1px;font-size:15px}
.sai-pricing-feature p{color:var(--txt2);line-height:1.4}
.sai-pricing-feature strong{color:var(--txt)}
.sai-pricing-cta{
  width:100%;padding:13px;border-radius:10px;
  font-size:15px;font-weight:700;cursor:pointer;border:none;
  transition:opacity .2s,background .2s;text-decoration:none;
  display:block;text-align:center;margin-top:12px;
}
.sai-pricing-cta.starter-btn{background:var(--bg3);color:var(--txt);border:1.5px solid var(--border2)}
.sai-pricing-cta.starter-btn:hover{background:var(--bg2)}
.sai-pricing-cta.pro-btn{background:var(--accent);color:#fff}
.sai-pricing-cta.pro-btn:hover{opacity:.88}
.sai-pricing-note{text-align:center;margin-top:24px;font-size:13px;color:var(--txt3)}

/* CTA */
.sai-cta-section{padding:100px 24px;background:#0f0d1a}
.sai-cta-inner{max-width:1080px;margin:0 auto;display:grid;grid-template-columns:1fr 1fr;gap:80px;align-items:center}
.sai-cta-copy{color:#fff}
.sai-cta-copy h2{font-size:clamp(28px,3.5vw,44px);font-weight:800;letter-spacing:-1px;margin-bottom:20px;line-height:1.15}
.sai-cta-copy p{color:rgba(255,255,255,.6);font-size:16px;line-height:1.75;margin-bottom:32px}
.sai-cta-detail{display:flex;align-items:center;gap:10px;font-size:14px;color:rgba(255,255,255,.5);margin-bottom:12px}
.sai-cta-detail svg{flex-shrink:0;color:#6d5ce6}
.sai-form-card{background:#1a1630;border:1px solid rgba(109,92,230,.25);border-radius:20px;padding:36px 32px;box-shadow:0 24px 60px rgba(0,0,0,.4)}
.sai-contact-form{display:flex;flex-direction:column;gap:20px}
.sai-form-success{display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center;padding:48px 24px;gap:16px;min-height:320px}
.sai-form-success-icon{width:72px;height:72px;border-radius:50%;background:rgba(15,168,118,0.12);display:flex;align-items:center;justify-content:center}
.sai-form-success h3{font-size:22px;font-weight:700;color:var(--txt);margin:0}
.sai-form-success p{color:var(--muted);font-size:15px;margin:0}
.sai-form-reset{margin-top:8px;background:none;border:1px solid rgba(109,92,230,0.4);color:#6d5ce6;border-radius:8px;padding:10px 22px;font-size:14px;cursor:pointer;transition:all .2s}
.sai-form-reset:hover{background:rgba(109,92,230,0.08)}
.sai-form-error{color:#e05c5c;font-size:13px;margin:0;padding:10px 14px;background:rgba(224,92,92,0.08);border-radius:8px;border:1px solid rgba(224,92,92,0.2)}
@keyframes spin{to{transform:rotate(360deg)}}
.sai-field{display:flex;flex-direction:column;gap:7px}
.sai-field label{font-size:13px;font-weight:600;color:rgba(255,255,255,.7);letter-spacing:.03em;text-transform:uppercase}
.sai-field input,.sai-field textarea{
  background:#ffffff !important;-webkit-appearance:none;
  -webkit-text-fill-color:#111 !important;color:#111 !important;
  border:1.5px solid rgba(109,92,230,.25);border-radius:10px;
  padding:12px 16px;font-size:15px;font-family:inherit;
  outline:none;transition:border-color .2s,box-shadow .2s;width:100%;box-sizing:border-box;
}
.sai-field input:focus,.sai-field textarea:focus{border-color:#6d5ce6;box-shadow:0 0 0 3px rgba(109,92,230,.15)}
.sai-field textarea{resize:vertical;min-height:120px}
.sai-form-row-2{display:grid;grid-template-columns:1fr 1fr;gap:16px}
.sai-form-submit{display:flex;align-items:center;justify-content:center;gap:10px;background:linear-gradient(135deg,#6d5ce6,#0fa876);color:#fff;border:none;border-radius:12px;padding:16px 24px;font-size:16px;font-weight:700;font-family:inherit;cursor:pointer;width:100%;transition:opacity .2s,transform .1s}
.sai-form-submit:hover{opacity:.9;transform:translateY(-1px)}
.sai-form-submit:active{transform:translateY(0)}
@media(max-width:768px){
  .sai-cta-inner{grid-template-columns:1fr;gap:48px;text-align:center}
  .sai-cta-detail{justify-content:center}
  .sai-form-row-2{grid-template-columns:1fr}
  .sai-form-card{padding:24px 20px}
}

/* FOOTER */
.sai-footer{
  border-top:1px solid var(--border);padding:48px 48px 40px;
  display:flex;justify-content:space-between;align-items:center;
  font-size:13px;color:var(--txt3);background:#fff;
}
.sai-footer > div:first-child{flex-shrink:0}
.sai-footer a{color:var(--txt3);text-decoration:none;transition:color .2s}
.sai-footer a:hover{color:var(--txt)}
.sai-footer-links{display:flex;gap:28px}

/* MODELS SHOWCASE */
.sai-models{background:var(--bg);scroll-margin-top:64px}
.sai-models-head{text-align:center;margin-bottom:40px}
.sai-models-head .sai-section-title{
  font-size:clamp(30px,4.5vw,56px);letter-spacing:-1.4px;line-height:1.08;
  text-wrap:balance;
}
.sai-models-prompt{
  display:inline-flex;align-items:center;gap:.28em;white-space:nowrap;
  padding:.14em .32em;background:var(--bg2);border:1px solid var(--border);border-radius:var(--radius);
  font-family:'Fira Code','Cascadia Code',monospace;font-size:.72em;letter-spacing:-.04em;line-height:1.2;
}
.sai-models-prompt-mark{color:var(--accent)}
.sai-models-prompt-caret{height:.8em;border-inline-start:.09em solid var(--accent)}
@media(prefers-reduced-motion:no-preference){
  .sai-models:target .sai-models-prompt-caret,
  .sai-models-prompt:hover .sai-models-prompt-caret{animation:sai-models-prompt-blink 1s step-end 3}
  @keyframes sai-models-prompt-blink{50%{opacity:0}}
}
.sai-models-title-accent{color:var(--accent)}
@supports (background-clip:text){
  @media(forced-colors:none){
    .sai-models-title-accent{
      background:linear-gradient(110deg,var(--accent),var(--accent2),var(--green));
      background-clip:text;color:transparent;
    }
  }
}
.sai-models-head .sai-section-sub{margin:0 auto}
.sai-models-grid{
  display:grid;grid-template-columns:repeat(4,minmax(0,1fr));
  gap:16px;list-style:none;
}
.sai-models-card{
  display:flex;flex-direction:column;align-items:flex-start;
  padding:24px;border:1.5px solid var(--border2);border-radius:16px;
  background:linear-gradient(180deg,var(--bg) 45%,var(--bg2));
  box-shadow:0 2px 12px rgba(0,0,0,.04);
}
@media(hover:hover) and (prefers-reduced-motion:no-preference){
  .sai-models-card{transition:transform .2s ease,border-color .2s ease,box-shadow .2s ease}
  .sai-models-card:hover{
    transform:translateY(-4px);border-color:var(--accent2);
    box-shadow:0 8px 24px rgba(109,92,230,.14);
  }
}
.sai-models-logo{
  display:grid;place-items:center;flex-shrink:0;width:48px;height:48px;margin-bottom:16px;
  background:var(--bg2);border:1px solid var(--border);border-radius:var(--radius);color:var(--txt);
}
.sai-models-card h3{margin-bottom:8px;font-size:20px;font-weight:700;line-height:1.25;color:var(--txt)}
.sai-models-card p{margin-bottom:16px;font-size:14px;line-height:1.6;color:var(--txt2)}
.sai-models-type{
  display:inline-block;margin-top:auto;padding:4px 9px;border-radius:999px;
  background:rgba(109,92,230,.09);color:var(--txt2);
  font-size:11px;font-weight:700;letter-spacing:.05em;text-transform:uppercase;
}
.sai-models-type[data-type="Local"]{background:rgba(15,168,118,.10)}

/* Responsive */
/* HAMBURGER */
.sai-hamburger{
  display:none;flex-direction:column;justify-content:center;align-items:center;
  width:40px;height:40px;cursor:pointer;gap:5px;padding:8px;
  border:none;background:transparent;border-radius:8px;flex-shrink:0;
}
.sai-hamburger span{
  display:block;width:22px;height:2px;background:var(--txt);border-radius:2px;
  transition:transform .28s ease,opacity .2s ease;
}
.sai-hamburger.open span:nth-child(1){transform:translateY(7px) rotate(45deg)}
.sai-hamburger.open span:nth-child(2){opacity:0;transform:scaleX(0)}
.sai-hamburger.open span:nth-child(3){transform:translateY(-7px) rotate(-45deg)}

/* MOBILE MENU PANEL */
.sai-mobile-menu{
  position:fixed;top:64px;left:0;right:0;z-index:98;
  background:rgba(255,255,255,0.97);backdrop-filter:blur(20px);
  border-bottom:1px solid var(--border);
  display:none;flex-direction:column;gap:0;
  visibility:hidden;
  transform:translateY(-8px);opacity:0;pointer-events:none;
  transition:transform .28s ease,opacity .25s ease;
}
.sai-mobile-menu.open{transform:translateY(0);opacity:1;pointer-events:all;visibility:visible}
.sai-mobile-menu a{
  display:block;padding:15px 24px;font-size:16px;font-weight:500;
  color:var(--txt2);text-decoration:none;border-bottom:1px solid var(--border);
  transition:color .15s,background .15s;
}
.sai-mobile-menu a:hover{color:var(--txt);background:var(--bg2)}
.sai-mobile-menu a:last-child{border-bottom:none}
.sai-mobile-login-link{
  margin:12px 24px 20px !important;
  background:var(--accent) !important;color:#fff !important;
  border-radius:8px;border-bottom:none !important;
  padding:13px 24px !important;text-align:center;font-weight:700 !important;
  display:flex !important;align-items:center;justify-content:center;gap:8px;
}
.sai-mobile-login-link:hover{opacity:.88;background:var(--accent) !important}

@media(max-width:1050px){.sai-nav-links{gap:16px}}
@media(max-width:900px){
  .sai-nav{padding:0 20px}
  .sai-nav-links{display:none}
  .sai-nav-cta{display:none}
  .sai-hamburger{display:flex}
  .sai-mobile-menu{
    display:flex;overflow-y:auto;
    max-height:calc(100vh - 64px);
    max-height:calc(100dvh - 64px);
  }
  .sai-mobile-menu a{flex-shrink:0}
  .sai-mockup-body{grid-template-columns:1fr;min-height:auto}
  .sai-mock-sidebar,.sai-mock-panel{display:none}
  .sai-mobile-strip{display:flex}
  .sai-stats-strip{grid-template-columns:1fr 1fr}
  .sai-stat:nth-child(2){border-right:none}
  .sai-pipeline-grid{grid-template-columns:1fr}
  .sai-features-grid{grid-template-columns:1fr 1fr}
  .sai-models-grid{grid-template-columns:repeat(2,minmax(0,1fr))}
  .sai-compare-grid{grid-template-columns:1fr}
  .sai-integ-grid{grid-template-columns:1fr}
  .sai-integ-grid.reverse{direction:ltr}
  .sai-pricing-grid{grid-template-columns:1fr;max-width:460px}
  .sai-pricing-card.featured{transform:none}
}
@media(max-width:600px){
  .sai-features-grid{grid-template-columns:1fr}
  .sai-models-grid{grid-template-columns:1fr}
  .sai-stats-strip{grid-template-columns:1fr 1fr}
  .sai-footer{flex-direction:column;gap:20px;text-align:center;padding:36px 20px 28px}
  .sai-footer-links{flex-wrap:wrap;justify-content:center;gap:8px 16px}
}
@media(max-width:480px){
  .sai-hero-badge{flex-wrap:wrap;justify-content:center;text-align:center;max-width:260px;padding:8px 18px;line-height:1.6;border-radius:20px}
  .sai-badge-part1{white-space:nowrap}
  .sai-badge-part2{white-space:nowrap}
}

/* TS QA DEEP DIVE */
.sai-tsqa{padding:100px 24px;background:linear-gradient(180deg,#f8f7ff 0%,#eef6f3 50%,#f6f7fb 100%);position:relative;overflow:hidden}
.sai-tsqa::before{content:'';position:absolute;top:0;left:0;right:0;bottom:0;background:radial-gradient(ellipse 50% 50% at 75% 30%,rgba(49,120,198,.06) 0%,transparent 65%);pointer-events:none}
.sai-tsqa::after{content:'';position:absolute;top:0;left:0;right:0;bottom:0;background:radial-gradient(ellipse 40% 45% at 20% 80%,rgba(15,168,118,.05) 0%,transparent 60%);pointer-events:none}
.sai-tsqa-wrap{max-width:1100px;margin:0 auto;position:relative;z-index:1}
.sai-tsqa-head{text-align:center;margin-bottom:64px}
.sai-tsqa-pill{display:inline-flex;align-items:center;gap:6px;background:rgba(49,120,198,.1);border:1px solid rgba(49,120,198,.3);color:#3178c6;font-size:12px;font-weight:700;letter-spacing:.08em;text-transform:uppercase;padding:6px 16px;border-radius:100px;margin-bottom:24px}
.sai-tsqa-pill-icon{font-size:14px;line-height:1}
.sai-tsqa-h2{font-size:clamp(36px,5vw,58px);font-weight:800;letter-spacing:-1.5px;line-height:1.08;color:#0f0d1a;margin:0 0 20px}
.sai-tsqa-h2 .ts-grad{background:linear-gradient(135deg,#3178c6 0%,#0fa876 100%);-webkit-background-clip:text;-webkit-text-fill-color:transparent;background-clip:text}
.sai-tsqa-sub{font-size:18px;color:#4b4768;max-width:620px;margin:0 auto;line-height:1.65}
.sai-tsqa-body{display:grid;grid-template-columns:1fr 1fr;gap:56px;align-items:start}
.sai-tsqa-mockup{background:#0f0d1a;border:1px solid rgba(49,120,198,.2);border-radius:16px;overflow:hidden;box-shadow:0 24px 64px rgba(49,120,198,.12),0 4px 16px rgba(0,0,0,.15),0 0 0 1px rgba(49,120,198,.08)}
.sai-tsqa-bar{height:38px;background:#161628;border-bottom:1px solid rgba(255,255,255,.06);display:flex;align-items:center;padding:0 14px;gap:7px}
.sai-tsqa-bar-title{margin-left:10px;font-size:12px;color:rgba(255,255,255,.3);font-weight:500;font-family:'JetBrains Mono',monospace}
.sai-tsqa-code{padding:16px 18px;border-bottom:1px solid rgba(255,255,255,.06);font-family:'JetBrains Mono','Fira Code',monospace;font-size:12px;line-height:1.8;min-height:130px}
.sai-tsqa-ln{display:flex;gap:12px;min-height:22px;padding:0 2px;border-left:2px solid transparent;transition:all .4s ease}
.sai-tsqa-num{color:#404060;width:24px;text-align:right;flex-shrink:0;user-select:none;font-size:11px}
.sai-tsqa-ct{white-space:pre;color:#e0e0f0;transition:color .3s}
.sai-tsqa-ct .kw{color:#a78bfa}
.sai-tsqa-ct .fn{color:#60a5fa}
.sai-tsqa-ct .str{color:#34d399}
.sai-tsqa-ct .ty{color:#fbbf24}
.sai-tsqa-ct .op{color:#7090b0}
.sai-tsqa-ct .cm{color:#4b6080}
.sai-tsqa-ln.ts-err{background:rgba(248,113,113,.08);border-left-color:rgba(248,113,113,.5)}
.sai-tsqa-ln.ts-err .sai-tsqa-ct{color:#fca5a5}
.sai-tsqa-ln.ts-fix{background:rgba(15,168,118,.08);border-left-color:rgba(15,168,118,.4)}
.sai-tsqa-ln.ts-fix .sai-tsqa-ct{color:#6ee7b7}
.sai-tsqa-squiggle{text-decoration:wavy underline #f87171;text-decoration-skip-ink:none;text-underline-offset:3px}
.sai-tsqa-compiler{padding:14px 18px;font-family:'JetBrains Mono','Fira Code',monospace;font-size:11.5px;line-height:1.7;min-height:120px;display:flex;flex-direction:column;gap:2px}
.sai-tsqa-tl{display:block;white-space:pre-wrap;word-break:break-all}
.sai-tsqa-tl.t-cmd{color:#7dd3fc;font-weight:600}
.sai-tsqa-tl.t-dim{color:rgba(255,255,255,.4)}
.sai-tsqa-tl.t-err{color:#fca5a5}
.sai-tsqa-tl.t-ok{color:#6ee7b7}
.sai-tsqa-tl.t-info{color:#60a5fa}
.sai-tsqa-tl.t-blank{height:8px}
.sai-tsqa-tl.t-heal{color:#a78bfa}
.sai-tsqa-pass-badge{display:inline-flex;align-items:center;gap:6px;background:linear-gradient(135deg,rgba(49,120,198,.3),rgba(10,168,118,.25));border:1px solid rgba(52,211,153,.4);color:#fff;padding:5px 13px;border-radius:6px;font-size:11.5px;font-weight:700;letter-spacing:.03em;animation:tsqaGlow 2s ease-in-out infinite}
@keyframes tsqaGlow{0%,100%{box-shadow:0 0 16px rgba(52,211,153,.15)}50%{box-shadow:0 0 32px rgba(52,211,153,.35),0 0 48px rgba(49,120,198,.15)}}
.sai-tsqa-fail-badge{display:inline-flex;align-items:center;gap:5px;background:rgba(248,113,113,.15);border:1px solid rgba(248,113,113,.3);color:#fca5a5;padding:4px 10px;border-radius:6px;font-size:11px;font-weight:700}
.sai-tsqa-cursor{display:inline-block;width:7px;height:13px;background:#3178c6;vertical-align:middle;margin-left:1px;animation:tsqaBlink .7s step-end infinite}
@keyframes tsqaBlink{0%,100%{opacity:1}50%{opacity:0}}
.sai-tsqa-checks-title{font-size:22px;font-weight:800;letter-spacing:-.5px;color:var(--txt);margin-bottom:8px;line-height:1.2}
.sai-tsqa-checks-sub{font-size:14px;color:var(--txt2);line-height:1.6;margin-bottom:28px}
.sai-tsqa-checks{display:flex;flex-direction:column;gap:8px}
.sai-tsqa-check{display:flex;align-items:center;gap:14px;padding:14px 16px;background:#fff;border:1.5px solid var(--border2);border-radius:12px;opacity:0;transform:translateY(10px);transition:all .45s ease}
.sai-tsqa-check.visible{opacity:1;transform:none}
.sai-tsqa-check.ts-passing{border-color:rgba(15,168,118,.35);background:rgba(15,168,118,.03)}
.sai-tsqa-check.ts-failing{border-color:rgba(248,113,113,.35);background:rgba(248,113,113,.03)}
.sai-tsqa-check.ts-healed{border-color:rgba(124,106,247,.35);background:rgba(124,106,247,.03)}
.sai-tsqa-check-icon{width:32px;height:32px;border-radius:9px;flex-shrink:0;display:flex;align-items:center;justify-content:center;font-size:14px;transition:all .35s ease}
.sai-tsqa-check-icon.pending{background:var(--bg3);border:1.5px solid var(--border2);color:var(--txt3)}
.sai-tsqa-check-icon.pass{background:rgba(15,168,118,.12);border:1.5px solid rgba(15,168,118,.3);color:#0fa876}
.sai-tsqa-check-icon.fail{background:rgba(248,113,113,.12);border:1.5px solid rgba(248,113,113,.3);color:#ef4444}
.sai-tsqa-check-icon.heal{background:rgba(124,106,247,.12);border:1.5px solid rgba(124,106,247,.3);color:#6d5ce6}
.sai-tsqa-check-text{flex:1}
.sai-tsqa-check-text strong{display:block;font-size:14px;color:var(--txt);margin-bottom:2px;transition:color .3s}
.sai-tsqa-check-text span{font-size:12px;color:var(--txt2);transition:color .3s}
.sai-tsqa-check-status{font-size:10px;padding:3px 9px;border-radius:5px;font-weight:700;letter-spacing:.3px;text-transform:uppercase;flex-shrink:0;transition:all .35s ease}
.sai-tsqa-check-status.waiting{background:var(--bg3);color:var(--txt3)}
.sai-tsqa-check-status.passed{background:rgba(15,168,118,.12);color:#0fa876}
.sai-tsqa-check-status.failed{background:rgba(248,113,113,.12);color:#ef4444}
.sai-tsqa-check-status.healed{background:rgba(124,106,247,.12);color:#6d5ce6}
.sai-tsqa-stats{display:grid;grid-template-columns:repeat(3,1fr);gap:0;border-top:1px solid rgba(49,120,198,.12);padding-top:56px;margin-top:72px}
.sai-tsqa-stat{text-align:center;padding:0 16px;position:relative}
.sai-tsqa-stat+.sai-tsqa-stat::before{content:'';position:absolute;left:0;top:20%;height:60%;width:1px;background:rgba(49,120,198,.12)}
.sai-tsqa-stat-n{display:block;font-size:48px;font-weight:800;letter-spacing:-2px;background:linear-gradient(135deg,#3178c6 0%,#0fa876 100%);-webkit-background-clip:text;-webkit-text-fill-color:transparent;background-clip:text;line-height:1;margin-bottom:10px}
.sai-tsqa-stat-l{font-size:13.5px;color:#4b4768;line-height:1.4}
@media(max-width:900px){.sai-tsqa-body{grid-template-columns:1fr;gap:40px}}
@media(max-width:600px){.sai-tsqa-stats{grid-template-columns:1fr;gap:28px}.sai-tsqa-stat+.sai-tsqa-stat::before{display:none}}
`;

export function LandingPage() {
  useEffect(() => {
    const prevOverflow = document.body.style.overflow;
    const prevBg = document.body.style.background;
    document.body.style.overflow = 'auto';
    document.body.style.background = '#ffffff';
    return () => {
      document.body.style.overflow = prevOverflow;
      document.body.style.background = prevBg;
    };
  }, []);

  // QA terminal animation
  useEffect(() => {
    const termOrNull = document.getElementById('qaTerm');
    if (!termOrNull) return;
    const term: HTMLElement = termOrNull;
    const stepEls = ['qaStep1','qaStep2','qaStep3','qaStep4'].map(id => document.getElementById(id));
    let cursor: HTMLElement | null = null;
    let fired = false;

    function setCursor(el: HTMLElement) {
      if (cursor && cursor.parentNode) cursor.parentNode.removeChild(cursor);
      cursor = document.createElement('span');
      cursor.className = 'qa-cursor';
      el.appendChild(cursor);
    }
    function removeCursor() {
      if (cursor && cursor.parentNode) cursor.parentNode.removeChild(cursor);
      cursor = null;
    }
    function scroll() { term.scrollTop = term.scrollHeight; }
    function instant(cls: string, html?: string): HTMLElement {
      const el = document.createElement('span');
      el.className = 'sai-tl ' + cls;
      if (html) el.innerHTML = html;
      term.appendChild(el);
      scroll();
      return el;
    }
    function typeIn(cls: string, text: string, speed: number, next: () => void) {
      removeCursor();
      const el = document.createElement('span');
      el.className = 'sai-tl ' + cls;
      term.appendChild(el);
      setCursor(el);
      let i = 0;
      function step() {
        if (i < text.length) {
          el.insertBefore(document.createTextNode(text[i++]), cursor);
          scroll();
          setTimeout(step, speed + Math.random() * speed * 0.35);
        } else { removeCursor(); next(); }
      }
      step();
    }
    function showDots(label: string, duration: number, next: () => void) {
      removeCursor();
      const el = document.createElement('span');
      el.className = 'sai-tl dim';
      term.appendChild(el);
      setCursor(el);
      let i = 0;
      const states = [label + ' .', label + ' ..', label + ' ...'];
      const iv = setInterval(() => { el.textContent = states[i++ % 3]; setCursor(el); scroll(); }, 320);
      setTimeout(() => { clearInterval(iv); if (el.parentNode) el.parentNode.removeChild(el); removeCursor(); next(); }, duration);
    }
    function activateStep(idx: number) {
      stepEls.forEach(s => s && s.classList.remove('qa-step-active'));
      if (stepEls[idx]) stepEls[idx]!.classList.add('qa-step-active');
    }
    function doneStep(idx: number) {
      if (stepEls[idx]) { stepEls[idx]!.classList.remove('qa-step-active'); stepEls[idx]!.classList.add('qa-step-done'); }
    }
    function wait(ms: number, fn: () => void) { setTimeout(fn, ms); }

    function run() {
      activateStep(0);
      typeIn('dim', '▶ Surgical edit applied — 3 lines changed in Dashboard.tsx', 20, () => {
        doneStep(0); instant('blank');
        wait(350, () => {
          activateStep(1);
          wait(150, () => {
            typeIn('cmd', '$ tsc --noEmit --strict', 32, () => {
              wait(180, () => {
                showDots('Compiling TypeScript', 1500, () => {
                  instant('err', 'src/components/Dashboard.tsx(142,18): error TS2345:');
                  wait(140, () => {
                    instant('err', '\u00a0\u00a0Argument of type \u2018string | undefined\u2019 is not');
                    wait(110, () => {
                      instant('err', '\u00a0\u00a0assignable to parameter of type \u2018string\u2019.');
                      wait(220, () => {
                        instant('err', 'src/components/Dashboard.tsx(156,9): error TS2322:');
                        wait(140, () => {
                          instant('err', '\u00a0\u00a0Type \u2018number\u2019 is not assignable to type \u2018string\u2019.');
                          wait(320, () => {
                            const warn = instant('warn', 'Found 2 errors.\u00a0\u00a0');
                            const badge = document.createElement('span');
                            badge.className = 'sai-score-fail';
                            badge.textContent = '❌ QA Score: 2 / 10';
                            warn.appendChild(badge); scroll();
                            doneStep(1);
                            wait(550, () => {
                              instant('blank'); instant('divider');
                              wait(380, () => {
                                activateStep(2);
                                wait(120, () => {
                                  instant('info', '↻ Auto-heal attempt 1 / 3');
                                  wait(280, () => {
                                    typeIn('dim', '  Sending 2 errors + full file to Claude Surgeon...', 17, () => {
                                      wait(380, () => {
                                        typeIn('dim', '  Claude: root cause → null guard + implicit coercion', 17, () => {
                                          wait(280, () => {
                                            instant('dim', '  Patch applied. Re-running tsc...');
                                            instant('blank');
                                            doneStep(2);
                                            wait(550, () => {
                                              activateStep(3);
                                              wait(120, () => {
                                                typeIn('cmd', '$ tsc --noEmit --strict', 32, () => {
                                                  wait(180, () => {
                                                    showDots('Compiling TypeScript', 1100, () => {
                                                      instant('ok', '✓\u00a0\u00a00 errors\u00a0\u00a0·\u00a0\u00a00 warnings');
                                                      wait(420, () => {
                                                        const passLine = instant('ok', '');
                                                        const badge2 = document.createElement('span');
                                                        badge2.className = 'sai-score-pass';
                                                        badge2.textContent = '✦ QA PASS · Score: 9.4 / 10 · Attempt 1 of 3';
                                                        passLine.appendChild(badge2); scroll();
                                                        doneStep(3);
                                                      });
                                                    });
                                                  });
                                                });
                                              });
                                            });
                                          });
                                        });
                                      });
                                    });
                                  });
                                });
                              });
                            });
                          });
                        });
                      });
                    });
                  });
                });
              });
            });
          });
        });
      });
    }

    const obs = new IntersectionObserver((entries) => {
      entries.forEach(e => { if (e.isIntersecting && !fired) { fired = true; obs.disconnect(); run(); } });
    }, { threshold: 0.25 });
    obs.observe(term);
    return () => obs.disconnect();
  }, []);

  // ── Tasks section animation ───────────────────────────────────────────────
  useEffect(() => {
    const mockup = document.getElementById('tasksMockup');
    if (!mockup) return;

    const promptText = mockup.querySelector('.sai-tasks-prompt-text') as HTMLElement;
    const tasksBody = mockup.querySelector('.sai-tasks-body') as HTMLElement;
    const tasksSummary = mockup.querySelector('.sai-tasks-summary') as HTMLElement;
    if (!promptText || !tasksBody || !tasksSummary) return;

    let fired = false;

    const tasks = [
      { text: 'Set up OAuth 2.0 provider config (Google, GitHub)', priority: 'high', priorityLabel: 'High' },
      { text: 'Create /api/auth/callback endpoint handler', priority: 'high', priorityLabel: 'High' },
      { text: 'Build JWT session token with refresh rotation', priority: 'high', priorityLabel: 'High' },
      { text: 'Add protected route middleware + useAuth hook', priority: 'med', priorityLabel: 'Med' },
      { text: 'Design login page with provider buttons', priority: 'med', priorityLabel: 'Med' },
      { text: 'Write integration tests for auth flow', priority: 'low', priorityLabel: 'Low' },
    ];

    function typePrompt(text: string, speed: number, done: () => void) {
      const cursor = document.createElement('span');
      cursor.className = 'sai-tasks-prompt-cursor';
      promptText.appendChild(cursor);
      let i = 0;
      function step() {
        if (i < text.length) {
          promptText.insertBefore(document.createTextNode(text[i++]), cursor);
          setTimeout(step, speed + Math.random() * speed * 0.4);
        } else {
          if (cursor.parentNode) cursor.parentNode.removeChild(cursor);
          done();
        }
      }
      step();
    }

    function run() {
      promptText.textContent = '';
      tasksBody.innerHTML = '';
      tasksSummary.classList.remove('visible');

      typePrompt('Build a user auth system with OAuth + JWT sessions', 28, () => {
        setTimeout(() => {
          // Show generating label
          const genLabel = document.createElement('div');
          genLabel.className = 'sai-tasks-gen-label';
          genLabel.innerHTML = '<span>\u2726 Generated Tasks</span><span class="sai-tasks-gen-line"></span><span>6 tasks</span>';
          genLabel.style.opacity = '0';
          genLabel.style.transition = 'opacity .4s ease';
          tasksBody.appendChild(genLabel);
          requestAnimationFrame(() => { genLabel.style.opacity = '1'; });

          // Stagger task items
          let idx = 0;
          function addTask() {
            if (idx >= tasks.length) {
              // All tasks added — show summary
              setTimeout(() => {
                tasksSummary.classList.add('visible');
                // Highlight first two tasks after a beat
                setTimeout(() => {
                  const items = tasksBody.querySelectorAll('.sai-task-item');
                  if (items[0]) items[0].classList.add('highlight');
                  if (items[1]) items[1].classList.add('highlight');
                }, 600);
              }, 400);
              return;
            }

            const t = tasks[idx];
            const el = document.createElement('div');
            el.className = 'sai-task-item';
            el.innerHTML = [
              '<div class="sai-task-checkbox"></div>',
              '<span class="sai-task-text">' + t.text + '</span>',
              '<span class="sai-task-priority ' + t.priority + '">' + t.priorityLabel + '</span>',
              '<span class="sai-task-status-badge generated">Generated</span>',
            ].join('');
            tasksBody.appendChild(el);

            // Trigger animation
            requestAnimationFrame(() => requestAnimationFrame(() => el.classList.add('visible')));

            idx++;
            setTimeout(addTask, 180 + Math.random() * 120);
          }

          setTimeout(addTask, 300);
        }, 500);
      });
    }

    const obsT = new IntersectionObserver((entries) => {
      entries.forEach(e => {
        if (e.isIntersecting && !fired) {
          fired = true;
          obsT.disconnect();
          run();
        }
      });
    }, { threshold: 0.25 });
    obsT.observe(mockup);
    return () => obsT.disconnect();
  }, []);

  // ── Hero mockup live animation ────────────────────────────────────────────
  useEffect(() => {
    // Inject hero animation CSS
    const heroStyle = document.createElement('style');
    heroStyle.id = 'sai-hero-anim-css';
    heroStyle.textContent = `
      .hero-step-indicator{display:flex;align-items:center;gap:10px;padding:10px 12px;border-radius:8px;border:1px solid var(--e-border);background:rgba(255,255,255,.02);margin-bottom:6px;transition:all .35s ease;opacity:.5}
      .hero-step-indicator.hero-active{opacity:1;border-color:rgba(124,106,247,.35);background:rgba(124,106,247,.08)}
      .hero-step-indicator.hero-done{opacity:1;border-color:rgba(15,168,118,.3);background:rgba(15,168,118,.06)}
      .hero-step-num{width:24px;height:24px;border-radius:50%;display:flex;align-items:center;justify-content:center;font-size:10px;font-weight:800;border:1.5px solid rgba(124,106,247,.3);color:#a78bfa;background:transparent;transition:all .3s;flex-shrink:0}
      .hero-active .hero-step-num{background:linear-gradient(135deg,#6d5ce6,#8b76f0);color:#fff;border-color:#6d5ce6;box-shadow:0 0 0 3px rgba(109,92,230,.15),0 2px 8px rgba(109,92,230,.3);transform:scale(1.1)}
      .hero-done .hero-step-num{background:linear-gradient(135deg,#0aa876,#34d399);color:#fff;border-color:#0aa876;box-shadow:0 0 0 3px rgba(10,168,118,.15)}
      .hero-step-label{font-size:10px;font-weight:700;text-transform:uppercase;letter-spacing:.5px;color:var(--e-txt3);transition:color .3s}
      .hero-active .hero-step-label{color:#a78bfa}
      .hero-done .hero-step-label{color:#34d399}
      .hero-step-desc{font-size:10px;color:var(--e-txt3);margin-top:1px;transition:color .3s;min-height:13px}
      .hero-active .hero-step-desc{color:var(--e-txt2)}
      .hero-done .hero-step-desc{color:var(--e-txt2)}
      .hero-cursor{display:inline-block;width:7px;height:13px;background:#a78bfa;vertical-align:middle;margin-left:2px;border-radius:1px;animation:heroBlink 1s step-end infinite}
      @keyframes heroBlink{0%,100%{opacity:1}50%{opacity:0}}
      .hero-input-cursor{display:inline-block;width:1px;height:14px;background:var(--e-txt2);vertical-align:middle;margin-left:1px;animation:heroBlink 1s step-end infinite}
      .hero-qa-line{display:block;margin:0;font-family:'JetBrains Mono','Fira Code',monospace;font-size:11px;line-height:1.7}
      .hero-qa-line.hq-cmd{color:#7dd3fc}
      .hero-qa-line.hq-dim{color:rgba(255,255,255,.4)}
      .hero-qa-line.hq-err{color:#fca5a5}
      .hero-qa-line.hq-ok{color:#6ee7b7}
      .hero-qa-line.hq-blank{height:10px}
      .hero-score-fail{display:inline-flex;align-items:center;gap:6px;background:rgba(248,113,113,.15);border:1px solid rgba(248,113,113,.35);color:#fca5a5;padding:4px 10px;border-radius:5px;font-size:11px;font-weight:700;animation:heroFlashRed .9s ease forwards}
      .hero-score-pass{display:inline-flex;align-items:center;gap:6px;background:linear-gradient(135deg,rgba(109,92,230,.35),rgba(10,168,118,.3));border:1px solid rgba(52,211,153,.5);color:#fff;padding:6px 14px;border-radius:7px;font-size:12px;font-weight:800;letter-spacing:.04em;box-shadow:0 0 24px rgba(52,211,153,.2);animation:heroGlowGreen 2.2s ease infinite}
      @keyframes heroFlashRed{0%{box-shadow:0 0 0 0 rgba(248,113,113,.7)}60%{box-shadow:0 0 0 10px rgba(248,113,113,0)}100%{box-shadow:none}}
      @keyframes heroGlowGreen{0%,100%{box-shadow:0 0 20px rgba(52,211,153,.2)}50%{box-shadow:0 0 40px rgba(52,211,153,.5),0 0 60px rgba(10,168,118,.25)}}
      .hero-code-line{opacity:0;transform:translateX(-8px);transition:opacity .35s ease,transform .35s ease}
      .hero-code-line.visible{opacity:1;transform:none}
      .hero-qa-mini{border-top:1px solid var(--e-border);padding:10px 16px;background:rgba(26,19,51,.6);font-family:'JetBrains Mono','Fira Code',monospace;font-size:11px;line-height:1.65;max-height:0;overflow:hidden;transition:max-height .4s ease}
      .hero-qa-mini.open{max-height:200px}
    `;
    document.head.appendChild(heroStyle);

    const mockup = document.querySelector('.sai-hero-mockup');
    if (!mockup) return () => heroStyle.remove();

    let fired = false;

    function run() {
      const codeArea = mockup!.querySelector('.sai-mock-code') as HTMLElement;
      const panelMessages = mockup!.querySelector('.sai-mock-messages') as HTMLElement;
      const inputEl = mockup!.querySelector('.sai-mock-input') as HTMLElement;
      if (!codeArea || !panelMessages || !inputEl) return;

      // ─── Prepare: clear static content ───────────────────────
      const origCodeHTML = codeArea.innerHTML;
      const origPanelHTML = panelMessages.innerHTML;
      const origInputText = inputEl.textContent || '';
      codeArea.innerHTML = '';
      inputEl.textContent = '';
      inputEl.style.color = 'var(--e-txt)';

      // Build pipeline steps in the panel
      panelMessages.innerHTML = '';
      const steps = [
        { id: 'heroS1', num: '1', label: 'Architect', desc: '' },
        { id: 'heroS2', num: '2', label: 'Surgeon', desc: '' },
        { id: 'heroS3', num: '3', label: 'QA Gate', desc: '' },
      ];
      steps.forEach(s => {
        const el = document.createElement('div');
        el.id = s.id;
        el.className = 'hero-step-indicator';
        el.innerHTML = `<div class="hero-step-num">${s.num}</div><div><div class="hero-step-label">${s.label}</div><div class="hero-step-desc" id="${s.id}-desc">${s.desc}</div></div>`;
        panelMessages.appendChild(el);
      });

      // Add a mini QA terminal area below the code
      let qaMini = mockup!.querySelector('.hero-qa-mini') as HTMLElement;
      if (!qaMini) {
        qaMini = document.createElement('div');
        qaMini.className = 'hero-qa-mini';
        const editor = codeArea.parentElement!;
        editor.appendChild(qaMini);
      }
      qaMini.innerHTML = '';

      // ─── Helpers ──────────────────────────────────────────────
      let cursorEl: HTMLElement | null = null;
      function setCursor(parent: HTMLElement) {
        removeCursorH();
        cursorEl = document.createElement('span');
        cursorEl.className = 'hero-cursor';
        parent.appendChild(cursorEl);
      }
      function removeCursorH() {
        if (cursorEl && cursorEl.parentNode) cursorEl.parentNode.removeChild(cursorEl);
        cursorEl = null;
      }
      function activateStep(idx: number) {
        steps.forEach((s, i) => {
          const el = document.getElementById(s.id);
          if (!el) return;
          el.classList.remove('hero-active');
          if (i === idx) el.classList.add('hero-active');
        });
      }
      function doneStep(idx: number) {
        const el = document.getElementById(steps[idx].id);
        if (el) { el.classList.remove('hero-active'); el.classList.add('hero-done'); }
      }
      function setStepDesc(idx: number, text: string) {
        const el = document.getElementById(steps[idx].id + '-desc');
        if (el) el.textContent = text;
      }
      function wait(ms: number, fn: () => void) { setTimeout(fn, ms); }

      function typeInInput(text: string, speed: number, done: () => void) {
        let cursor = document.createElement('span');
        cursor.className = 'hero-input-cursor';
        inputEl.appendChild(cursor);
        let i = 0;
        function step() {
          if (i < text.length) {
            inputEl.insertBefore(document.createTextNode(text[i++]), cursor);
            setTimeout(step, speed + Math.random() * speed * 0.4);
          } else {
            if (cursor.parentNode) cursor.parentNode.removeChild(cursor);
            done();
          }
        }
        step();
      }

      // Code lines to inject
      const codeLines: Array<{ln: string; cls: string; html: string}> = [
        {ln:'47', cls:'', html:'<span class="sai-kw">const</span> <span class="sai-fn">handleSend</span> = <span class="sai-kw">async</span> () =&gt; {'},
        {ln:'48', cls:'', html:'  <span class="sai-kw">if</span> (!input.trim()) <span class="sai-kw">return</span>;'},
        {ln:'49', cls:'', html:'  <span class="sai-fn">setIsLoading</span>(<span class="sai-kw">true</span>);'},
        {ln:'50', cls:'del', html:'<span class="sai-op">-</span>  <span class="sai-kw">const</span> res = <span class="sai-kw">await</span> <span class="sai-fn">fetch</span>(<span class="sai-str">\'<wbr>/api/chat\'</span>, {'},
        {ln:'51', cls:'del', html:'<span class="sai-op">-</span>    method: <span class="sai-str">\'POST\'</span>, body: input'},
        {ln:'52', cls:'del', html:'<span class="sai-op">-</span>  });'},
        {ln:'50', cls:'add', html:'<span class="sai-op">+</span>  <span class="sai-kw">const</span> res = <span class="sai-kw">await</span> <span class="sai-fn">streamSurgicalEdit</span>({'},
        {ln:'51', cls:'add', html:'<span class="sai-op">+</span>    prompt: input, fileIds: sessionFiles'},
        {ln:'52', cls:'add', html:'<span class="sai-op">+</span>  });'},
        {ln:'53', cls:'', html:'  <span class="sai-kw">const</span> data = <span class="sai-kw">await</span> res.<span class="sai-fn">json</span>();'},
        {ln:'54', cls:'', html:'  <span class="sai-fn">setMessages</span>(prev =&gt; [...prev, data]);'},
        {ln:'55', cls:'', html:'};'},
        {ln:'57', cls:'', html:'<span class="sai-cm">// Surgeon applied 3 lines · QA passed ✓</span>'},
      ];

      function injectCodeLines(startIdx: number, endIdx: number, delay: number, done: () => void) {
        let idx = startIdx;
        function next() {
          if (idx > endIdx) { done(); return; }
          const line = codeLines[idx];
          const el = document.createElement('div');
          el.className = `sai-line ${line.cls} hero-code-line`;
          el.innerHTML = `<span class="sai-ln">${line.ln}</span><span class="sai-ct">${line.html}</span>`;
          codeArea.appendChild(el);
          // Trigger reflow then animate
          requestAnimationFrame(() => requestAnimationFrame(() => el.classList.add('visible')));
          idx++;
          setTimeout(next, delay);
        }
        next();
      }

      function addQALine(cls: string, text: string): HTMLElement {
        const el = document.createElement('span');
        el.className = 'hero-qa-line ' + cls;
        el.textContent = text;
        qaMini.appendChild(el);
        return el;
      }

      // ─── Animation sequence ──────────────────────────────────
      // Phase 1: Type user prompt
      typeInInput('Refactor fetch to use streaming API', 35, () => {
        wait(400, () => {
          // Phase 2: Architect
          activateStep(0);
          setStepDesc(0, 'Analyzing codebase...');
          wait(800, () => {
            setStepDesc(0, 'Small targeted change → Surgeon path');
            wait(600, () => {
              setStepDesc(0, 'Plan: replace fetch() → streamSurgicalEdit()');
              wait(500, () => {
                doneStep(0);
                setStepDesc(0, '✓ Plan ready · 3 lines · ChatPanel.tsx');

                // Phase 3: Surgeon — inject code
                wait(350, () => {
                  activateStep(1);
                  setStepDesc(1, 'Operating on ChatPanel.tsx...');
                  // Context lines first
                  injectCodeLines(0, 2, 100, () => {
                    wait(300, () => {
                      // Deletion lines
                      setStepDesc(1, 'Removing old fetch() calls...');
                      injectCodeLines(3, 5, 120, () => {
                        wait(400, () => {
                          // Addition lines
                          setStepDesc(1, 'Inserting streamSurgicalEdit()...');
                          injectCodeLines(6, 8, 120, () => {
                            wait(300, () => {
                              // Remaining context
                              injectCodeLines(9, 12, 80, () => {
                                doneStep(1);
                                setStepDesc(1, '✓ 3 lines replaced · Patch applied');

                                // Phase 4: QA Gate
                                wait(400, () => {
                                  activateStep(2);
                                  setStepDesc(2, 'Running type checker...');
                                  qaMini.classList.add('open');

                                  wait(200, () => {
                                    addQALine('hq-cmd', '$ tsc --noEmit --strict');
                                    wait(600, () => {
                                      addQALine('hq-dim', 'Compiling TypeScript...');
                                      wait(900, () => {
                                        addQALine('hq-ok', '✓ 0 errors  ·  0 warnings');
                                        setStepDesc(2, 'Type check passed');
                                        wait(300, () => {
                                          addQALine('hq-blank', '');
                                          const passLine = addQALine('hq-ok', '');
                                          const badge = document.createElement('span');
                                          badge.className = 'hero-score-pass';
                                          badge.textContent = '✦ QA PASS · Score: 9.8 / 10';
                                          passLine.appendChild(badge);
                                          doneStep(2);
                                          setStepDesc(2, '✓ All checks passed');
                                        });
                                      });
                                    });
                                  });
                                });
                              });
                            });
                          });
                        });
                      });
                    });
                  });
                });
              });
            });
          });
        });
      });
    }

    const obs = new IntersectionObserver((entries) => {
      entries.forEach(e => {
        if (e.isIntersecting && !fired) {
          fired = true;
          obs.disconnect();
          run();
        }
      });
    }, { threshold: 0.15 });
    obs.observe(mockup);

    return () => {
      obs.disconnect();
      heroStyle.remove();
    };
  }, []);

  // ── TypeScript QA deep-dive animation ──────────────────────────────────
  useEffect(() => {
    const mockup = document.getElementById('tsqaMockup');
    if (!mockup) return;

    const compiler = document.getElementById('tsqaCompiler') as HTMLElement;
    const errLine = document.getElementById('tsqaErrLine') as HTMLElement;
    const fixLine = document.getElementById('tsqaFixLine') as HTMLElement;
    if (!compiler || !errLine || !fixLine) return;

    const checkIds = ['tsqaC1','tsqaC2','tsqaC3','tsqaC4','tsqaC5'];
    let fired = false;
    let cursorEl: HTMLElement | null = null;

    function setCur(parent: HTMLElement) {
      rmCur();
      cursorEl = document.createElement('span');
      cursorEl.className = 'sai-tsqa-cursor';
      parent.appendChild(cursorEl);
    }
    function rmCur() {
      if (cursorEl && cursorEl.parentNode) cursorEl.parentNode.removeChild(cursorEl);
      cursorEl = null;
    }
    function addLine(cls: string, text?: string): HTMLElement {
      const el = document.createElement('span');
      el.className = 'sai-tsqa-tl ' + cls;
      if (text) el.textContent = text;
      compiler.appendChild(el);
      compiler.scrollTop = compiler.scrollHeight;
      return el;
    }
    function typeLine(cls: string, text: string, speed: number, done: () => void) {
      rmCur();
      const el = document.createElement('span');
      el.className = 'sai-tsqa-tl ' + cls;
      compiler.appendChild(el);
      setCur(el);
      let i = 0;
      function step() {
        if (i < text.length) {
          el.insertBefore(document.createTextNode(text[i++]), cursorEl);
          compiler.scrollTop = compiler.scrollHeight;
          setTimeout(step, speed + Math.random() * speed * 0.35);
        } else { rmCur(); done(); }
      }
      step();
    }
    function showCheck(idx: number, done?: () => void) {
      const el = document.getElementById(checkIds[idx]);
      if (el) el.classList.add('visible');
      if (done) setTimeout(done, 120);
    }
    function setCheckState(idx: number, state: 'pass' | 'fail' | 'heal') {
      const el = document.getElementById(checkIds[idx]);
      const icon = document.getElementById(checkIds[idx] + 'Icon');
      const status = document.getElementById(checkIds[idx] + 'Status');
      if (!el || !icon || !status) return;
      el.classList.remove('ts-passing','ts-failing','ts-healed');
      icon.classList.remove('pending','pass','fail','heal');
      status.classList.remove('waiting','passed','failed','healed');
      if (state === 'pass') {
        el.classList.add('ts-passing');
        icon.classList.add('pass'); icon.textContent = '✓';
        status.classList.add('passed'); status.textContent = 'Passed';
      } else if (state === 'fail') {
        el.classList.add('ts-failing');
        icon.classList.add('fail'); icon.textContent = '✗';
        status.classList.add('failed'); status.textContent = 'Failed';
      } else {
        el.classList.add('ts-healed');
        icon.classList.add('heal'); icon.textContent = '↻';
        status.classList.add('healed'); status.textContent = 'Healed';
      }
    }
    function wait(ms: number, fn: () => void) { setTimeout(fn, ms); }

    function run() {
      compiler.innerHTML = '';

      // Phase 1: Reveal checks one by one
      let ci = 0;
      function revealNext() {
        if (ci >= checkIds.length) { wait(300, startCompile); return; }
        showCheck(ci, () => { ci++; setTimeout(revealNext, 140); });
      }
      revealNext();

      function startCompile() {
        // Highlight error line
        errLine.classList.add('ts-err');

        typeLine('t-cmd', '$ tsc --noEmit --strict UserService.ts', 25, () => {
          wait(200, () => {
            addLine('t-blank');
            // Checks 1 & 2 pass immediately
            setCheckState(0, 'pass');
            wait(300, () => {
              setCheckState(1, 'pass');
              wait(400, () => {
                addLine('t-dim', 'Compiling with strictNullChecks...');
                wait(700, () => {
                  addLine('t-err', 'UserService.ts(8,23): error TS2532:');
                  wait(120, () => {
                    addLine('t-err', '  Object is possibly \'undefined\'.');
                    wait(120, () => {
                      addLine('t-err', '  user.email.toUpperCase()');
                      wait(100, () => {
                        addLine('t-err', '       ~~~~~');
                        wait(350, () => {
                          // Check 3 fails
                          setCheckState(2, 'fail');
                          wait(200, () => {
                            // Check 4 also flags
                            setCheckState(3, 'fail');
                            wait(300, () => {
                              const warnLine = addLine('t-err', '');
                              const badge = document.createElement('span');
                              badge.className = 'sai-tsqa-fail-badge';
                              badge.textContent = '❌ 1 error · QA Score: 2 / 10';
                              warnLine.appendChild(badge);
                              compiler.scrollTop = compiler.scrollHeight;

                              // Phase 2: Auto-heal
                              wait(700, () => {
                                addLine('t-blank');
                                addLine('t-heal', '↻ Auto-heal attempt 1 / 3');
                                wait(350, () => {
                                  typeLine('t-heal', '  Claude: TS2532 → optional chaining + nullish coalescing', 15, () => {
                                    wait(300, () => {
                                      addLine('t-dim', '  Patching line 8...');
                                      // Swap code lines
                                      wait(400, () => {
                                        errLine.classList.remove('ts-err');
                                        errLine.style.display = 'none';
                                        fixLine.style.display = '';
                                        fixLine.classList.add('ts-fix');
                                        setCheckState(2, 'heal');
                                        setCheckState(3, 'heal');

                                        // Phase 3: Re-run
                                        wait(500, () => {
                                          addLine('t-blank');
                                          typeLine('t-cmd', '$ tsc --noEmit --strict UserService.ts', 25, () => {
                                            wait(200, () => {
                                              addLine('t-dim', 'Compiling with strictNullChecks...');
                                              wait(800, () => {
                                                addLine('t-ok', '✓  0 errors  ·  0 warnings');
                                                setCheckState(0, 'pass');
                                                setCheckState(1, 'pass');
                                                setCheckState(2, 'pass');
                                                wait(200, () => {
                                                  setCheckState(3, 'pass');
                                                  wait(200, () => {
                                                    setCheckState(4, 'pass');
                                                    wait(350, () => {
                                                      addLine('t-blank');
                                                      const passEl = addLine('t-ok', '');
                                                      const passBadge = document.createElement('span');
                                                      passBadge.className = 'sai-tsqa-pass-badge';
                                                      passBadge.textContent = '✦ QA PASS · Score: 9.6 / 10 · Auto-healed';
                                                      passEl.appendChild(passBadge);
                                                      compiler.scrollTop = compiler.scrollHeight;
                                                    });
                                                  });
                                                });
                                              });
                                            });
                                          });
                                        });
                                      });
                                    });
                                  });
                                });
                              });
                            });
                          });
                        });
                      });
                    });
                  });
                });
              });
            });
          });
        });
      }
    }

    const obs = new IntersectionObserver((entries) => {
      entries.forEach(e => {
        if (e.isIntersecting && !fired) {
          fired = true;
          obs.disconnect();
          run();
        }
      });
    }, { threshold: 0.2 });
    obs.observe(mockup);
    return () => obs.disconnect();
  }, []);

  // ── Diff demo animation ─────────────────────────────────────────────────
  useEffect(() => {
    const container = document.getElementById('diffDemo');
    if (!container) return;

    let fired = false;
    let cursorEl: HTMLElement | null = null;

    function setCursor(parent: HTMLElement) {
      removeCursor();
      cursorEl = document.createElement('span');
      cursorEl.className = 'sai-diff-cursor';
      parent.appendChild(cursorEl);
    }
    function removeCursor() {
      if (cursorEl && cursorEl.parentNode) cursorEl.parentNode.removeChild(cursorEl);
      cursorEl = null;
    }

    const diffLines: { sign: string; signCls: string; code: string; lineCls: string; codeStyle: string }[] = [
      { sign: '·', signCls: 'n', code: '  if (!input.trim()) return;', lineCls: '', codeStyle: 'color:#404060' },
      { sign: '·', signCls: 'n', code: '  setIsLoading(true);', lineCls: '', codeStyle: 'color:#404060' },
      { sign: '−', signCls: 'm', code: "  const res = await fetch('/api/chat', {", lineCls: 'minus', codeStyle: '' },
      { sign: '−', signCls: 'm', code: "    method: 'POST', body: input", lineCls: 'minus', codeStyle: '' },
      { sign: '−', signCls: 'm', code: '  });', lineCls: 'minus', codeStyle: '' },
      { sign: '+', signCls: 'p', code: '  const res = await streamSurgicalEdit({', lineCls: 'plus', codeStyle: '' },
      { sign: '+', signCls: 'p', code: '    prompt: input, fileIds: sessionFiles', lineCls: 'plus', codeStyle: '' },
      { sign: '+', signCls: 'p', code: '  });', lineCls: 'plus', codeStyle: '' },
      { sign: '·', signCls: 'n', code: '  const data = await res.json();', lineCls: '', codeStyle: 'color:#404060' },
    ];

    function typeText(parent: HTMLElement, text: string, speed: number, done: () => void) {
      removeCursor();
      setCursor(parent);
      let i = 0;
      function step() {
        if (i < text.length) {
          parent.insertBefore(document.createTextNode(text[i++]), cursorEl);
          setTimeout(step, speed + Math.random() * speed * 0.3);
        } else {
          removeCursor();
          done();
        }
      }
      step();
    }

    function run() {
      if (!container) return;
      container.innerHTML = '';

      // Phase 1: type a status line like the QA terminal
      const statusLine = document.createElement('div');
      statusLine.style.cssText = 'font-size:11px;color:#a78bfa;font-weight:600;margin-bottom:12px;padding:0 8px;min-height:18px;';
      container.appendChild(statusLine);

      typeText(statusLine, '▶ Surgeon · SEARCH/REPLACE on ChatPanel.tsx lines 50–52', 18, () => {
        // Phase 2: add a small gap
        setTimeout(() => {
          const spacer = document.createElement('div');
          spacer.style.height = '4px';
          container.appendChild(spacer);

          // Phase 3: reveal diff lines one by one
          let idx = 0;
          function addNext() {
            if (idx >= diffLines.length) {
              // Phase 4: show applied badge after all lines
              setTimeout(() => {
                const badge = document.createElement('div');
                badge.style.cssText = 'margin-top:14px;padding:0 8px;';
                const inner = document.createElement('span');
                inner.style.cssText = 'display:inline-flex;align-items:center;gap:6px;background:rgba(52,211,153,.12);border:1px solid rgba(52,211,153,.3);color:#34d399;padding:4px 12px;border-radius:6px;font-size:11.5px;font-weight:700;animation:passGlow 1.8s ease-in-out infinite;';
                inner.textContent = '✓ 3 lines replaced · Patch applied · QA passed';
                badge.appendChild(inner);
                badge.style.opacity = '0';
                badge.style.transform = 'translateY(6px)';
                badge.style.transition = 'opacity .5s ease, transform .5s ease';
                container!.appendChild(badge);
                requestAnimationFrame(() => requestAnimationFrame(() => {
                  badge.style.opacity = '1';
                  badge.style.transform = 'none';
                }));
              }, 300);
              return;
            }

            const d = diffLines[idx];
            const line = document.createElement('div');
            line.className = 'sai-diff-line ' + d.lineCls + ' anim';

            const sign = document.createElement('span');
            sign.className = 'sai-diff-sign ' + d.signCls;
            sign.textContent = d.sign;

            const code = document.createElement('span');
            code.className = 'sai-diff-code';
            code.textContent = d.code;
            if (d.codeStyle) code.style.cssText = d.codeStyle;

            line.appendChild(sign);
            line.appendChild(code);
            container!.appendChild(line);

            // Trigger reflow then animate visible
            requestAnimationFrame(() => requestAnimationFrame(() => line.classList.add('visible')));

            idx++;
            // Deletions and additions get more dramatic timing
            const delay = d.lineCls === 'minus' ? 220 : d.lineCls === 'plus' ? 200 : 120;
            setTimeout(addNext, delay);
          }
          addNext();
        }, 250);
      });
    }

    const obs = new IntersectionObserver((entries) => {
      entries.forEach(e => {
        if (e.isIntersecting && !fired) {
          fired = true;
          obs.disconnect();
          run();
        }
      });
    }, { threshold: 0.25 });
    obs.observe(container);
    return () => obs.disconnect();
  }, []);

  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const [formSuccess, setFormSuccess] = useState(false);
  const [formSubmitting, setFormSubmitting] = useState(false);
  const [formError, setFormError] = useState('');

  async function handleContactSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = e.currentTarget;
    setFormSubmitting(true);
    setFormError('');
    try {
      const data = new FormData(form);
      const res = await fetch('https://formspree.io/f/mzdwkojb', {
        method: 'POST',
        body: data,
        headers: { Accept: 'application/json' },
      });
      if (res.ok) {
        setFormSuccess(true);
        form.reset();
      } else {
        const json = await res.json().catch(() => ({}));
        setFormError((json as any)?.error || 'Something went wrong. Please try again.');
      }
    } catch {
      setFormError('Network error. Please check your connection and try again.');
    } finally {
      setFormSubmitting(false);
    }
  }
  const closeMobileMenu = () => setMobileMenuOpen(false);

  return (
    <>
      {/* Inline style tag — renders with first paint, prevents FOUC */}
      <style dangerouslySetInnerHTML={{ __html: CSS }} />
      {/* NAV */}
      <nav className="sai-nav">
        <a href="#" className="sai-nav-logo">
          <img src="/surgical-ai-logo.svg" alt="Surgical AI" width={122} height={36} />
        </a>
        <ul className="sai-nav-links">
          <li><a href="#how-it-works">How it works</a></li>
          <li><a href="#features">Features</a></li>
          <li><a href="#multi-agent">Multi-Agent</a></li>
          <li><a href="#models">Models</a></li>
          <li><a href="#integrations">Integrations</a></li>
          <li><a href="#pricing">Pricing</a></li>
          <li><a href="#compare">Compare</a></li>
        </ul>
        <button
          className={`sai-hamburger${mobileMenuOpen ? ' open' : ''}`}
          onClick={() => setMobileMenuOpen(v => !v)}
          aria-label="Toggle menu"
          aria-expanded={mobileMenuOpen}
          aria-controls="landing-mobile-menu"
        >
          <span/><span/><span/>
        </button>
        <a href="/login" className="sai-nav-cta">
          <LoginIcon style={{ fontSize: 16 }} />
          Login
        </a>
      </nav>

      {/* MOBILE MENU */}
      <div id="landing-mobile-menu" className={`sai-mobile-menu${mobileMenuOpen ? ' open' : ''}`}>
        <a href="#how-it-works" onClick={closeMobileMenu}>How it works</a>
        <a href="#features" onClick={closeMobileMenu}>Features</a>
        <a href="#multi-agent" onClick={closeMobileMenu}>Multi-Agent</a>
        <a href="#models" onClick={closeMobileMenu}>Models</a>
        <a href="#integrations" onClick={closeMobileMenu}>Integrations</a>
        <a href="#pricing" onClick={closeMobileMenu}>Pricing</a>
        <a href="#compare" onClick={closeMobileMenu}>Compare</a>
        <a href="/login" className="sai-mobile-login-link">
          <LoginIcon style={{ fontSize: 16 }} />
          Login to SurgicalAI
        </a>
      </div>

      {/* HERO */}
      <section className="sai-hero">
        <div className="sai-hero-glow"></div>
        <div className="sai-hero-badge">
          <span className="sai-hero-badge-dot"></span>
          <span className="sai-badge-part1">AI-assisted coding&nbsp;·&nbsp;</span>
          <span className="sai-badge-part2">Architect&nbsp;+&nbsp;Surgeon</span>
        </div>
        <h1 className="sai-h1">Code edits with<br/><span>surgical precision</span></h1>
        <p className="sai-hero-sub">SurgicalAI sends an Architect to plan, a Surgeon to operate, and a QA agent to verify. Zero guessing. Zero silent failures.</p>
        <div className="sai-hero-actions">
          <a href="/login" className="sai-btn-primary">
            <LoginIcon style={{ fontSize: 16 }} />
            Login to SurgicalAI
          </a>
          <a href="#how-it-works" className="sai-btn-secondary">See how it works →</a>
        </div>

        {/* APP MOCKUP */}
        <div className="sai-hero-mockup">
          <div className="sai-mockup-titlebar">
            <div className="sai-dot sai-dot-r"></div>
            <div className="sai-dot sai-dot-y"></div>
            <div className="sai-dot sai-dot-g"></div>
            <span className="sai-titlebar-text">SurgicalAI — ChatPanel.tsx</span>
          </div>
          <div className="sai-mockup-body">
            {/* Sidebar */}
            <div className="sai-mock-sidebar">
              <div className="sai-sidebar-section">Project</div>
              <div className="sai-mock-file active">
                <svg className="sai-file-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                  <path d="M14 2H6a2 2 0 00-2 2v16a2 2 0 002 2h12a2 2 0 002-2V8z"/><polyline points="14,2 14,8 20,8"/>
                </svg>
                ChatPanel.tsx
              </div>
              <div className="sai-mock-file">
                <svg className="sai-file-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                  <path d="M14 2H6a2 2 0 00-2 2v16a2 2 0 002 2h12a2 2 0 002-2V8z"/><polyline points="14,2 14,8 20,8"/>
                </svg>
                pipeline.py
              </div>
              <div className="sai-mock-file">
                <svg className="sai-file-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                  <path d="M14 2H6a2 2 0 00-2 2v16a2 2 0 002 2h12a2 2 0 002-2V8z"/><polyline points="14,2 14,8 20,8"/>
                </svg>
                surgical_editor.py
              </div>
              <div className="sai-mock-file">
                <svg className="sai-file-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                  <path d="M14 2H6a2 2 0 00-2 2v16a2 2 0 002 2h12a2 2 0 002-2V8z"/><polyline points="14,2 14,8 20,8"/>
                </svg>
                linter_validator.py
              </div>
              <div style={{marginTop:'16px'}}>
                <div className="sai-sidebar-section">Git</div>
                <div className="sai-mock-file"><span style={{fontSize:'10px',color:'#34d399',marginRight:'4px'}}>●</span>fix/surgeon-patch</div>
                <div className="sai-mock-file" style={{color:'#404060'}}><span style={{fontSize:'10px',marginRight:'4px'}}>○</span>main</div>
              </div>
            </div>

            {/* Code Editor */}
            <div className="sai-mock-editor">
              <div className="sai-editor-tabs">
                <div className="sai-mock-tab active">ChatPanel.tsx</div>
                <div className="sai-mock-tab">pipeline.py</div>
              </div>
              <div className="sai-mock-code">
                <div className="sai-line"><span className="sai-ln">47</span><span className="sai-ct"><span className="sai-kw">const</span> <span className="sai-fn">handleSend</span> = <span className="sai-kw">async</span> () =&gt; {'{'}</span></div>
                <div className="sai-line"><span className="sai-ln">48</span><span className="sai-ct">  <span className="sai-kw">if</span> (!input.trim()) <span className="sai-kw">return</span>;</span></div>
                <div className="sai-line"><span className="sai-ln">49</span><span className="sai-ct">  <span className="sai-fn">setIsLoading</span>(<span className="sai-kw">true</span>);</span></div>
                <div className="sai-line del"><span className="sai-ln">50</span><span className="sai-ct"><span className="sai-op">-</span>  <span className="sai-kw">const</span> res = <span className="sai-kw">await</span> <span className="sai-fn">fetch</span>(<span className="sai-str">'/api/chat'</span>, {'{'}</span></div>
                <div className="sai-line del"><span className="sai-ln">51</span><span className="sai-ct"><span className="sai-op">-</span>    method: <span className="sai-str">'POST'</span>, body: input</span></div>
                <div className="sai-line del"><span className="sai-ln">52</span><span className="sai-ct"><span className="sai-op">-</span>  {'}'});</span></div>
                <div className="sai-line add"><span className="sai-ln">50</span><span className="sai-ct"><span className="sai-op">+</span>  <span className="sai-kw">const</span> res = <span className="sai-kw">await</span> <span className="sai-fn">streamSurgicalEdit</span>({'{'}</span></div>
                <div className="sai-line add"><span className="sai-ln">51</span><span className="sai-ct"><span className="sai-op">+</span>    prompt: input, fileIds: sessionFiles</span></div>
                <div className="sai-line add"><span className="sai-ln">52</span><span className="sai-ct"><span className="sai-op">+</span>  {'}'});</span></div>
                <div className="sai-line"><span className="sai-ln">53</span><span className="sai-ct">  <span className="sai-kw">const</span> data = <span className="sai-kw">await</span> res.<span className="sai-fn">json</span>();</span></div>
                <div className="sai-line"><span className="sai-ln">54</span><span className="sai-ct">  <span className="sai-fn">setMessages</span>(prev =&gt; [...prev, data]);</span></div>
                <div className="sai-line"><span className="sai-ln">55</span><span className="sai-ct">{'}'};</span></div>
                <div className="sai-line"><span className="sai-ln">57</span><span className="sai-ct"><span className="sai-cm">{'// Surgeon applied 3 lines · QA passed ✓'}</span></span></div>
                <div className="sai-line"><span className="sai-ln">58</span><span className="sai-ct"><span className="sai-kw">return</span> (</span></div>
                <div className="sai-line"><span className="sai-ln">59</span><span className="sai-ct">  &lt;<span className="sai-ty">ChatContainer</span>&gt;</span></div>
                <div className="sai-line"><span className="sai-ln">60</span><span className="sai-ct">    &lt;<span className="sai-ty">MessageList</span> messages={'{messages}'}/&gt;<span className="sai-cursor-blink"></span></span></div>
              </div>
            </div>

            {/* Mobile pipeline strip — hidden on desktop, visible on mobile */}
            <div className="sai-mobile-strip">
              <div className="sai-mobile-strip-row">
                <span className="sai-mobile-strip-icon">🏛</span>
                <div>
                  <span className="sai-mobile-strip-label">Architect · Plan</span>
                  <span className="sai-mobile-strip-text">Small targeted change · Routing → Surgeon path</span>
                </div>
              </div>
              <div className="sai-mobile-strip-row">
                <span className="sai-mobile-strip-icon">⚡</span>
                <div>
                  <span className="sai-mobile-strip-label">Surgeon · SEARCH/REPLACE</span>
                  <span className="sai-mobile-strip-text">3 lines replaced · ChatPanel.tsx · confidence 98%</span>
                </div>
              </div>
              <div className="sai-mobile-strip-row">
                <span className="sai-mobile-strip-icon">✅</span>
                <div>
                  <span className="sai-mobile-strip-label" style={{color:'#34d399'}}>QA · TypeScript</span>
                  <span className="sai-mobile-strip-text">0 errors · build clean · applied to file</span>
                </div>
              </div>
            </div>

            {/* Chat/Pipeline Panel */}
            <div className="sai-mock-panel">
              <div className="sai-panel-header">
                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5">
                  <circle cx="12" cy="12" r="3"/><path d="M12 1v4M12 19v4M4.22 4.22l2.83 2.83M16.95 16.95l2.83 2.83M1 12h4M19 12h4M4.22 19.78l2.83-2.83M16.95 7.05l2.83-2.83"/>
                </svg>
                Pipeline
                <span className="sai-panel-badge sai-badge-arch">Architect</span>
              </div>
              <div className="sai-mock-messages">
                <div className="sai-msg sai-msg-user sai-typed">Add streaming to handleSend and wire it to the Surgical editor</div>
                <div className="sai-msg sai-msg-arch sai-typed2">
                  <strong style={{color:'#e0e0f0',fontSize:'11px',display:'block',marginBottom:'4px'}}>🏛 Architect · Plan</strong>
                  Small targeted change in ChatPanel.tsx line 50–52. Routing → Surgeon path (focused window).
                </div>
                <div className="sai-msg-step sai-typed3">
                  <span className="sai-step-icon">⚡</span>
                  <div>
                    <span className="sai-step-label">Surgeon · SEARCH/REPLACE</span>
                    <span className="sai-step-text">3 lines replaced · ChatPanel.tsx · confidence 98%</span>
                  </div>
                </div>
                <div className="sai-msg-step">
                  <span className="sai-step-icon">✅</span>
                  <div>
                    <span className="sai-step-label" style={{color:'#34d399'}}>QA · TypeScript</span>
                    <span className="sai-step-text">0 errors · build clean · applied to file</span>
                  </div>
                </div>
              </div>
              <div className="sai-mock-input-bar">
                <div className="sai-mock-input">Ask SurgicalAI…</div>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* STATS */}
      <section style={{padding:'0 24px 80px'}}>
        <div className="sai-container">
          <div className="sai-stats-strip">
            <div className="sai-stat"><div className="sai-stat-num"><span>2</span></div><div className="sai-stat-label">AI Roles — Architect &amp; Surgeon</div></div>
            <div className="sai-stat"><div className="sai-stat-num"><span>0</span></div><div className="sai-stat-label">Silent failures — hard errors only</div></div>
            <div className="sai-stat"><div className="sai-stat-num">32<span>K</span></div><div className="sai-stat-label">Token ceiling for large rewrites</div></div>
            <div className="sai-stat"><div className="sai-stat-num"><span>3×</span></div><div className="sai-stat-label">Auto-heal retries on TS lint fail</div></div>
          </div>
        </div>
      </section>

      {/* HOW IT WORKS */}
      <section id="how-it-works" className="sai-section" style={{background:'var(--bg2)'}}>
        <div className="sai-container">
          <div className="sai-pipeline-grid">
            <div>
              <div className="sai-section-label">How it works</div>
              <h2 className="sai-section-title">Symbol-anchored&nbsp;edits.<br/>One source of truth.</h2>
              <p className="sai-section-sub" style={{marginBottom:'48px'}}>Every change passes through a strict four-stage pipeline. No shortcuts, no guessing.</p>
              <div className="sai-pipeline-steps">
                <div className="sai-pipe-step">
                  <div className="sai-pipe-step-num">1</div>
                  <div>
                    <h3>Live symbol index, not line numbers</h3>
                    <p>Before writing a single character, Surgical AI parses every uploaded file into a symbol map of every function, class, interface, and export by name. Edits are anchored to those symbols, not stale line ranges that break with every rebase.</p>
                    <span className="sai-pipe-tag sai-tag-arch">Surgical AI · powered by Claude</span>
                  </div>
                </div>
                <div className="sai-pipe-step">
                  <div className="sai-pipe-step-num">2</div>
                  <div>
                    <h3>Size-based routing</h3>
                    <p>Changes under 250 lines route to the precise XML edit path. Larger multi-region changes, or anything containing redesign or rewrite keywords, escalate to a full 32K token context pass automatically.</p>
                    <span className="sai-pipe-tag sai-tag-surg">Auto-routed</span>
                  </div>
                </div>
                <div className="sai-pipe-step">
                  <div className="sai-pipe-step-num">3</div>
                  <div>
                    <h3>Structured XML edits, streamed live</h3>
                    <p>Surgical AI generates structured <code style={{fontSize:'12px',color:'var(--accent)'}}>{'<surgical_edit>'}</code> XML blocks as it streams, machine-parsed and applied to the live file. No full-file overwrites. Every change anchored to the symbol resolved at runtime.</p>
                    <span className="sai-pipe-tag sai-tag-surg">Surgical AI · powered by Claude</span>
                  </div>
                </div>
                <div className="sai-pipe-step">
                  <div className="sai-pipe-step-num">4</div>
                  <div>
                    <h3>QA auto-heals on failure</h3>
                    <p>After every change, <code style={{fontSize:'12px',color:'var(--accent)'}}>tsc</code> or <code style={{fontSize:'12px',color:'var(--accent)'}}>pyflakes</code> runs immediately. Any error triggers up to 3 auto-heal rounds. Each attempt feeds the raw linter output and the live file back into Claude, not a snapshot.</p>
                    <span className="sai-pipe-tag sai-tag-qa">QA · Auto-heal</span>
                  </div>
                </div>
              </div>
            </div>
            <div className="sai-pipeline-visual">
              <div style={{background:'#0d0d14',border:'1px solid rgba(255,255,255,.08)',borderRadius:'12px',overflow:'hidden',fontFamily:"'JetBrains Mono','Fira Code',monospace",boxShadow:'0 24px 60px rgba(0,0,0,.5)'}}>
                <div style={{background:'#1a1a2e',padding:'10px 16px',display:'flex',alignItems:'center',gap:'8px',borderBottom:'1px solid rgba(255,255,255,.06)'}}>
                  <span style={{width:'12px',height:'12px',borderRadius:'50%',background:'#ff5f57',display:'inline-block'}}></span>
                  <span style={{width:'12px',height:'12px',borderRadius:'50%',background:'#febc2e',display:'inline-block'}}></span>
                  <span style={{width:'12px',height:'12px',borderRadius:'50%',background:'#28c840',display:'inline-block'}}></span>
                  <span style={{flex:1,textAlign:'center',fontSize:'11px',color:'rgba(255,255,255,.3)',letterSpacing:'.5px'}}>surgical-ai / pipeline · live</span>
                </div>
                <div style={{position:'relative'}}>
                  <div style={{position:'absolute',left:'29px',top:'24px',bottom:'24px',width:'2px',background:'linear-gradient(to bottom,#7c3aed,#3b82f6,#10b981,#f59e0b)',opacity:.35,borderRadius:'2px'}}></div>

                  {/* Step 1 — Symbol Index */}
                  <div style={{padding:'20px 20px 20px 56px',borderBottom:'1px solid rgba(255,255,255,.05)',position:'relative'}}>
                    <div style={{position:'absolute',left:'22px',top:'22px',width:'16px',height:'16px',borderRadius:'50%',background:'#7c3aed',boxShadow:'0 0 8px rgba(124,58,237,.6)',display:'flex',alignItems:'center',justifyContent:'center',fontSize:'9px',color:'#fff',fontWeight:'700'}}>1</div>
                    <div style={{fontSize:'10px',color:'rgba(124,58,237,.9)',fontWeight:'700',letterSpacing:'.6px',textTransform:'uppercase',marginBottom:'6px'}}>Symbol Index</div>
                    <div style={{fontSize:'11px',color:'rgba(255,255,255,.8)',marginBottom:'6px',lineHeight:'1.6'}}>
                      <span style={{color:'#7c3aed'}}>$</span> <span style={{color:'#a78bfa'}}>parse</span> ChatPanel.tsx UserService.ts pipeline.py
                    </div>
                    <div style={{fontSize:'10px',color:'rgba(255,255,255,.4)',lineHeight:'1.7'}}>
                      <span style={{color:'#34d399'}}>✓</span> handleSend() · UserService · run_surgeon()<br/>
                      <span style={{color:'#34d399'}}>✓</span> 847 symbols indexed · anchors resolved
                    </div>
                  </div>

                  {/* Step 2 — Routing */}
                  <div style={{padding:'20px 20px 20px 56px',borderBottom:'1px solid rgba(255,255,255,.05)',position:'relative'}}>
                    <div style={{position:'absolute',left:'22px',top:'22px',width:'16px',height:'16px',borderRadius:'50%',background:'#3b82f6',boxShadow:'0 0 8px rgba(59,130,246,.6)',display:'flex',alignItems:'center',justifyContent:'center',fontSize:'9px',color:'#fff',fontWeight:'700'}}>2</div>
                    <div style={{fontSize:'10px',color:'rgba(59,130,246,.9)',fontWeight:'700',letterSpacing:'.6px',textTransform:'uppercase',marginBottom:'6px'}}>Routing</div>
                    <div style={{fontSize:'11px',color:'rgba(255,255,255,.8)',marginBottom:'6px',lineHeight:'1.6'}}>
                      <span style={{color:'#3b82f6'}}>~</span> region_size=<span style={{color:'#93c5fd'}}>6</span> threshold=<span style={{color:'#93c5fd'}}>250</span> keywords=<span style={{color:'#fbbf24'}}>none</span>
                    </div>
                    <div style={{fontSize:'10px',color:'rgba(255,255,255,.4)'}}>
                      <span style={{color:'#60a5fa'}}>&gt;</span> XML edit path selected
                    </div>
                  </div>

                  {/* Step 3 — Applying Edit */}
                  <div style={{padding:'20px 20px 20px 56px',borderBottom:'1px solid rgba(255,255,255,.05)',position:'relative'}}>
                    <div style={{position:'absolute',left:'22px',top:'22px',width:'16px',height:'16px',borderRadius:'50%',background:'#10b981',boxShadow:'0 0 8px rgba(16,185,129,.6)',display:'flex',alignItems:'center',justifyContent:'center',fontSize:'9px',color:'#fff',fontWeight:'700'}}>3</div>
                    <div style={{fontSize:'10px',color:'rgba(16,185,129,.9)',fontWeight:'700',letterSpacing:'.6px',textTransform:'uppercase',marginBottom:'6px'}}>Applying Edit</div>
                    <div style={{fontSize:'11px',color:'rgba(255,255,255,.8)',marginBottom:'6px',lineHeight:'1.6'}}>
                      <span style={{color:'#f87171'}}>-</span> {'  const res = await fetch(\'/api/chat\'...'}<br/>
                      <span style={{color:'#34d399'}}>+</span> {'  const res = await streamSurgicalEdit({'}
                    </div>
                    <div style={{fontSize:'10px',color:'rgba(255,255,255,.4)'}}>
                      anchor: <span style={{color:'#6ee7b7'}}>handleSend()</span> · 3 lines · live file <span className="sai-cursor-blink" style={{background:'#10b981'}}></span>
                    </div>
                  </div>

                  {/* Step 4 — QA */}
                  <div style={{padding:'20px 20px 20px 56px',position:'relative'}}>
                    <div style={{position:'absolute',left:'22px',top:'22px',width:'16px',height:'16px',borderRadius:'50%',background:'#f59e0b',boxShadow:'0 0 8px rgba(245,158,11,.6)',display:'flex',alignItems:'center',justifyContent:'center',fontSize:'9px',color:'#fff',fontWeight:'700'}}>4</div>
                    <div style={{fontSize:'10px',color:'rgba(245,158,11,.9)',fontWeight:'700',letterSpacing:'.6px',textTransform:'uppercase',marginBottom:'6px'}}>QA</div>
                    <div style={{fontSize:'11px',color:'rgba(255,255,255,.8)',marginBottom:'6px',lineHeight:'1.6'}}>
                      <span style={{color:'#f59e0b'}}>$</span> tsc --strict --noEmit ChatPanel.tsx
                    </div>
                    <div style={{fontSize:'10px',color:'rgba(255,255,255,.4)'}}>
                      <span style={{color:'#34d399'}}>✓</span> <span style={{color:'#34d399',fontWeight:'700'}}>0 errors</span> · score 9/10 · change committed
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* DIFF DEMO */}
      <section className="sai-section" id="features">
        <div className="sai-container">
          <div className="sai-section-label" style={{marginBottom:'16px'}}>Precision editing</div>
          <h2 className="sai-section-title" style={{marginBottom:'12px'}}>The Surgeon never guesses</h2>
          <p className="sai-section-sub" style={{marginBottom:'48px'}}>Every SEARCH string is extracted live from the file on disk. If it doesn't match exactly, the operation fails loudly — never silently.</p>
          <div className="sai-diff-section">
            <div className="sai-diff-header">
              <span className="sai-diff-filename">ChatPanel.tsx</span>
              <span style={{color:'#404060',fontSize:'12px'}}>lines 50–52</span>
              <span className="sai-diff-badge surg">Surgeon · SEARCH/REPLACE</span>
            </div>
            <div id="diffDemo" className="sai-diff-body"></div>
          </div>
        </div>
      </section>

      {/* FEATURES */}
      <section className="sai-section" style={{paddingTop:'0',background:'var(--bg2)'}}>
        <div className="sai-container">
          <div className="sai-section-label" style={{marginBottom:'16px'}}>Capabilities</div>
          <h2 className="sai-section-title" style={{marginBottom:'48px'}}>Built for real codebases</h2>
          <div className="sai-features-grid">
            <div className="sai-feat-card"><div className="sai-feat-icon">🏛</div><h3>Symbol-anchored edits</h3><p>Every change is anchored to a named function, class, or export in the live file, not a line number that breaks on the next rebase.</p></div>
            <div className="sai-feat-card"><div className="sai-feat-icon">🔬</div><h3>Structured XML edits</h3><p>Surgical AI generates structured <code>{'<surgical_edit>'}</code> XML streamed live, machine-parsed and applied to the exact symbol location in the live file.</p></div>
            <div className="sai-feat-card"><div className="sai-feat-icon">⚡</div><h3>Size-based routing</h3><p>Small changes route to the XML edit path. Large multi-region rewrites escalate to a full 32K token pass. Routing is automatic.</p></div>
            <div className="sai-feat-card"><div className="sai-feat-icon">✅</div><h3>QA with auto-heal</h3><p><code>tsc</code> or <code>pyflakes</code> runs after every change. Hard errors trigger up to 3 auto-heal attempts, each with the raw linter output and live file.</p></div>
            <div className="sai-feat-card"><div className="sai-feat-icon">🔁</div><h3>Retry &amp; backoff</h3><p>Anthropic 529 overload errors are retried with exponential backoff (10s, 20s, 40s) before surfacing a failure. Your pipeline keeps running.</p></div>
            <div className="sai-feat-card"><div className="sai-feat-icon">📡</div><h3>Real-time streaming</h3><p>Every pipeline stage (symbol resolution, routing decision, XML edits, QA) streams live to the UI. You see the thinking as it happens.</p></div>
          </div>
        </div>
      </section>

      {/* QA SHOWCASE */}
      <section className="sai-qa-section" id="qa">
        <div className="sai-qa-wrap">
          <div className="sai-qa-head">
            <div className="sai-qa-pill"><span className="sai-qa-pill-dot"></span>Zero-Defect Engine</div>
            <h2 className="sai-qa-h2">QA that <span className="grad">actually bites</span></h2>
            <p className="sai-qa-sub">Every surgical edit is TypeScript-compiled, scored out of 10, and automatically healed by Claude — before a single line touches your repo.</p>
          </div>
          <div className="sai-qa-body">
            <div className="sai-qa-steps">
              <div className="sai-qa-step" id="qaStep1">
                <div className="sai-qa-step-num">01</div>
                <div className="sai-qa-step-text">
                  <strong>Surgeon applies the edit</strong>
                  <p>SEARCH/REPLACE lands on the exact region — no full-file overwrite. Focused window only.</p>
                </div>
              </div>
              <div className="sai-qa-connector"></div>
              <div className="sai-qa-step" id="qaStep2">
                <div className="sai-qa-step-num">02</div>
                <div className="sai-qa-step-text">
                  <strong>TypeScript audit fires immediately</strong>
                  <p>tsc runs with <code>--noEmit --strict</code>. Any <code>error TS####</code> line hard-fails the score to ≤ 3 — no exceptions.</p>
                </div>
              </div>
              <div className="sai-qa-connector"></div>
              <div className="sai-qa-step" id="qaStep3">
                <div className="sai-qa-step-num">03</div>
                <div className="sai-qa-step-text">
                  <strong>Auto-heal loop kicks in</strong>
                  <p>Claude receives every raw error + the full live file. Up to 3 retry attempts, each with a fresh tsc run.</p>
                </div>
              </div>
              <div className="sai-qa-connector"></div>
              <div className="sai-qa-step is-pass" id="qaStep4">
                <div className="sai-qa-step-num">✓</div>
                <div className="sai-qa-step-text">
                  <strong>Clean pass — or hard stop</strong>
                  <p>Zero errors → score 9+ → change committed. Still failing after 3 heals? Pipeline halts and tells you exactly why.</p>
                </div>
              </div>
            </div>
            <div className="sai-qa-terminal" id="qaTerminal">
              <div className="sai-term-bar">
                <span className="sai-term-btn r"></span>
                <span className="sai-term-btn y"></span>
                <span className="sai-term-btn g"></span>
                <span className="sai-term-title">surgicalai — QA Audit · Dashboard.tsx</span>
              </div>
              <div className="sai-term-body" id="qaTerm"></div>
            </div>
          </div>
          <div className="sai-qa-stats">
            <div className="sai-qa-stat"><span className="sai-qa-stat-n">3×</span><span className="sai-qa-stat-l">Auto-heal retries<br/>per change</span></div>
            <div className="sai-qa-stat"><span className="sai-qa-stat-n">0</span><span className="sai-qa-stat-l">Silent failures —<br/>every error surfaces</span></div>
            <div className="sai-qa-stat"><span className="sai-qa-stat-n">≤3</span><span className="sai-qa-stat-l">Hard-fail score on<br/>any TS error</span></div>
            <div className="sai-qa-stat"><span className="sai-qa-stat-n">10</span><span className="sai-qa-stat-l">Point scoring<br/>per change</span></div>
          </div>
        </div>
      </section>

      {/* TS QA DEEP DIVE */}
      <section className="sai-tsqa">
        <div className="sai-tsqa-wrap">
          <div className="sai-tsqa-head">
            <div className="sai-tsqa-pill">
              <span className="sai-tsqa-pill-icon">TS</span>
              TypeScript-First QA
            </div>
            <h2 className="sai-tsqa-h2">Strict mode. <span className="ts-grad">Zero escape hatches.</span></h2>
            <p className="sai-tsqa-sub">Every surgical edit is compiled with TypeScript's strictest flags. Type errors don't slip through — they get caught, diagnosed, and auto-healed before your code is touched.</p>
          </div>
          <div className="sai-tsqa-body">
            {/* Left: compiler mockup */}
            <div className="sai-tsqa-mockup" id="tsqaMockup">
              <div className="sai-tsqa-bar">
                <span className="sai-term-btn r"></span>
                <span className="sai-term-btn y"></span>
                <span className="sai-term-btn g"></span>
                <span className="sai-tsqa-bar-title">tsc — strict · UserService.ts</span>
              </div>
              <div className="sai-tsqa-code" id="tsqaCode">
                <div className="sai-tsqa-ln"><span className="sai-tsqa-num">1</span><span className="sai-tsqa-ct"><span className="kw">interface</span> <span className="ty">User</span> {'{'}</span></div>
                <div className="sai-tsqa-ln"><span className="sai-tsqa-num">2</span><span className="sai-tsqa-ct">  id: <span className="ty">string</span>;</span></div>
                <div className="sai-tsqa-ln"><span className="sai-tsqa-num">3</span><span className="sai-tsqa-ct">  name: <span className="ty">string</span>;</span></div>
                <div className="sai-tsqa-ln"><span className="sai-tsqa-num">4</span><span className="sai-tsqa-ct">  email?: <span className="ty">string</span>;</span></div>
                <div className="sai-tsqa-ln"><span className="sai-tsqa-num">5</span><span className="sai-tsqa-ct">{'}'};</span></div>
                <div className="sai-tsqa-ln"><span className="sai-tsqa-num">6</span><span className="sai-tsqa-ct"></span></div>
                <div className="sai-tsqa-ln"><span className="sai-tsqa-num">7</span><span className="sai-tsqa-ct"><span className="kw">function</span> <span className="fn">getDisplayName</span>(user: <span className="ty">User</span>): <span className="ty">string</span> {'{'}</span></div>
                <div className="sai-tsqa-ln" id="tsqaErrLine"><span className="sai-tsqa-num">8</span><span className="sai-tsqa-ct">  <span className="kw">const</span> label = <span className="sai-tsqa-squiggle">user.email.toUpperCase()</span>;</span></div>
                <div className="sai-tsqa-ln" id="tsqaFixLine" style={{display:'none'}}><span className="sai-tsqa-num">8</span><span className="sai-tsqa-ct">  <span className="kw">const</span> label = user.email?.<span className="fn">toUpperCase</span>() ?? user.name;</span></div>
                <div className="sai-tsqa-ln"><span className="sai-tsqa-num">9</span><span className="sai-tsqa-ct">  <span className="kw">return</span> <span className="str">`${'{'}</span><span className="str">label{'}'} (${'{'}</span><span className="str">user.id{'}'})`</span>;</span></div>
                <div className="sai-tsqa-ln"><span className="sai-tsqa-num">10</span><span className="sai-tsqa-ct">{'}'};</span></div>
              </div>
              <div className="sai-tsqa-compiler" id="tsqaCompiler"></div>
            </div>
            {/* Right: checklist */}
            <div>
              <h3 className="sai-tsqa-checks-title">Every flag. Every check.<br/>Every time.</h3>
              <p className="sai-tsqa-checks-sub">The QA gate runs the full TypeScript compiler against your edit — not a linter, not a regex. Real <code style={{background:'rgba(49,120,198,.1)',color:'#3178c6',padding:'2px 6px',borderRadius:'4px',fontFamily:"'JetBrains Mono',monospace",fontSize:'12px',border:'1px solid rgba(49,120,198,.2)'}}>tsc</code> with your project's tsconfig.</p>
              <div className="sai-tsqa-checks">
                <div className="sai-tsqa-check" id="tsqaC1">
                  <div className="sai-tsqa-check-icon pending" id="tsqaC1Icon">⚙</div>
                  <div className="sai-tsqa-check-text">
                    <strong>--strict enabled</strong>
                    <span>strictNullChecks, noImplicitAny, strictFunctionTypes</span>
                  </div>
                  <span className="sai-tsqa-check-status waiting" id="tsqaC1Status">Waiting</span>
                </div>
                <div className="sai-tsqa-check" id="tsqaC2">
                  <div className="sai-tsqa-check-icon pending" id="tsqaC2Icon">📦</div>
                  <div className="sai-tsqa-check-text">
                    <strong>--noEmit validation</strong>
                    <span>Type-checks without generating output files</span>
                  </div>
                  <span className="sai-tsqa-check-status waiting" id="tsqaC2Status">Waiting</span>
                </div>
                <div className="sai-tsqa-check" id="tsqaC3">
                  <div className="sai-tsqa-check-icon pending" id="tsqaC3Icon">🔍</div>
                  <div className="sai-tsqa-check-text">
                    <strong>Null safety analysis</strong>
                    <span>Optional chaining, nullish coalescing, strict null guards</span>
                  </div>
                  <span className="sai-tsqa-check-status waiting" id="tsqaC3Status">Waiting</span>
                </div>
                <div className="sai-tsqa-check" id="tsqaC4">
                  <div className="sai-tsqa-check-icon pending" id="tsqaC4Icon">🧬</div>
                  <div className="sai-tsqa-check-text">
                    <strong>Type assignability</strong>
                    <span>TS2322, TS2345 — argument and assignment mismatches</span>
                  </div>
                  <span className="sai-tsqa-check-status waiting" id="tsqaC4Status">Waiting</span>
                </div>
                <div className="sai-tsqa-check" id="tsqaC5">
                  <div className="sai-tsqa-check-icon pending" id="tsqaC5Icon">🔄</div>
                  <div className="sai-tsqa-check-text">
                    <strong>Auto-heal verification</strong>
                    <span>Claude re-reads error + live file, patches, and re-runs tsc</span>
                  </div>
                  <span className="sai-tsqa-check-status waiting" id="tsqaC5Status">Waiting</span>
                </div>
              </div>
            </div>
          </div>
          <div className="sai-tsqa-stats">
            <div className="sai-tsqa-stat"><span className="sai-tsqa-stat-n">--strict</span><span className="sai-tsqa-stat-l">Full strict mode<br/>on every compile</span></div>
            <div className="sai-tsqa-stat"><span className="sai-tsqa-stat-n">TS2345</span><span className="sai-tsqa-stat-l">Real error codes<br/>not regex guesses</span></div>
            <div className="sai-tsqa-stat"><span className="sai-tsqa-stat-n">3×</span><span className="sai-tsqa-stat-l">Auto-heal retries<br/>fresh file each time</span></div>
          </div>
        </div>
      </section>

      {/* GITHUB INTEGRATION */}
      <section id="integrations" className="sai-section">
        <div className="sai-container">
          <div className="sai-integ-grid">
            <div>
              <div className="sai-integ-logo-badge">
                <svg width="20" height="20" viewBox="0 0 24 24" fill="var(--txt)"><path d="M12 2C6.477 2 2 6.477 2 12c0 4.418 2.865 8.167 6.839 9.49.5.092.682-.217.682-.482 0-.237-.009-.868-.013-1.703-2.782.604-3.369-1.342-3.369-1.342-.454-1.155-1.11-1.463-1.11-1.463-.908-.62.069-.608.069-.608 1.003.07 1.531 1.03 1.531 1.03.892 1.529 2.341 1.087 2.91.832.092-.647.35-1.088.636-1.338-2.22-.253-4.555-1.11-4.555-4.943 0-1.091.39-1.984 1.029-2.683-.103-.253-.446-1.27.098-2.647 0 0 .84-.269 2.75 1.026A9.578 9.578 0 0112 6.836a9.59 9.59 0 012.504.337c1.909-1.295 2.748-1.026 2.748-1.026.546 1.377.202 2.394.1 2.647.64.699 1.028 1.592 1.028 2.683 0 3.842-2.339 4.687-4.566 4.935.359.309.678.919.678 1.852 0 1.336-.012 2.415-.012 2.743 0 .267.18.578.688.48C19.138 20.164 22 16.418 22 12c0-5.523-4.477-10-10-10z"/></svg>
                GitHub Integration
              </div>
              <div className="sai-section-label">Version Control</div>
              <h2 className="sai-section-title">Branch-aware.<br/>PR-ready.</h2>
              <p className="sai-section-sub">SurgicalAI knows your branch, your open PRs, and your commit history. Every edit is scoped to the right context — no cross-branch contamination.</p>
              <div className="sai-integ-bullets">
                <div className="sai-integ-bullet">
                  <div className="sai-integ-bullet-icon">🌿</div>
                  <div>
                    <h4>Branch-scoped edits</h4>
                    <p>The Architect reads your active branch before planning. Changes are always committed to the correct branch.</p>
                  </div>
                </div>
                <div className="sai-integ-bullet">
                  <div className="sai-integ-bullet-icon">🔀</div>
                  <div>
                    <h4>Auto PR creation</h4>
                    <p>After a successful surgical edit session, SurgicalAI can open a pull request with a descriptive title and diff summary.</p>
                  </div>
                </div>
                <div className="sai-integ-bullet">
                  <div className="sai-integ-bullet-icon">📜</div>
                  <div>
                    <h4>Commit history awareness</h4>
                    <p>The pipeline can inspect recent commits to understand intent and avoid re-introducing reverted code.</p>
                  </div>
                </div>
              </div>
            </div>
            <div>
              <div className="sai-integ-mockup">
                <div className="sai-integ-titlebar">
                  <div className="sai-dot sai-dot-r"></div>
                  <div className="sai-dot sai-dot-y"></div>
                  <div className="sai-dot sai-dot-g"></div>
                  <span className="sai-integ-tbtitle">surgicalai / Pull Requests</span>
                </div>
                <div className="sai-integ-body">
                  <div className="sai-integ-section-label">Open</div>
                  <div className="sai-integ-row active">
                    <div className="sai-integ-dot green"></div>
                    <span style={{flex:1}}>feat: streaming SEARCH/REPLACE surgeon path</span>
                    <span className="sai-integ-badge-sm open">Open</span>
                  </div>
                  <div className="sai-integ-row active">
                    <div className="sai-integ-dot green"></div>
                    <span style={{flex:1}}>fix: QA auto-heal 3 retry attempts</span>
                    <span className="sai-integ-badge-sm review">Review</span>
                  </div>
                  <div className="sai-integ-row">
                    <div className="sai-integ-dot green"></div>
                    <span style={{flex:1}}>fix: async direct rewrite AsyncAnthropic</span>
                    <span className="sai-integ-badge-sm open">Open</span>
                  </div>
                  <div className="sai-integ-section-divider"></div>
                  <div className="sai-integ-section-label">Merged</div>
                  <div className="sai-integ-row">
                    <div className="sai-integ-dot purple"></div>
                    <span style={{flex:1}}>fix: remove DELETE fast-path</span>
                    <span className="sai-integ-badge-sm merged">Merged</span>
                  </div>
                  <div className="sai-integ-row">
                    <div className="sai-integ-dot purple"></div>
                    <span style={{flex:1}}>feat: size-based routing threshold 250L</span>
                    <span className="sai-integ-badge-sm merged">Merged</span>
                  </div>
                  <div className="sai-integ-row">
                    <div className="sai-integ-dot purple"></div>
                    <span style={{flex:1}}>feat: Claude Surgeon model routing</span>
                    <span className="sai-integ-badge-sm merged">Merged</span>
                  </div>
                  <div className="sai-integ-section-divider"></div>
                  <div className="sai-integ-section-label">Active Branch</div>
                  <div className="sai-integ-row active">
                    <div className="sai-integ-dot green"></div>
                    <span style={{flex:1,fontFamily:'monospace',fontSize:'11px'}}>feat/landing-page</span>
                    <span className="sai-integ-meta">2 commits ahead</span>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* LINEAR INTEGRATION */}
      <section className="sai-section" style={{background:'var(--bg2)'}}>
        <div className="sai-container">
          <div className="sai-integ-grid reverse">
            <div>
              <div className="sai-integ-logo-badge">
                <svg width="20" height="20" viewBox="0 0 100 100" fill="none"><circle cx="50" cy="50" r="50" fill="#5E6AD2"/><path d="M17.55 64.64L35.36 82.45a34.43 34.43 0 01-17.81-17.81zm-3.36-8.97l30.14 30.14a34.5 34.5 0 01-9.99-3.35L17.9 64.12a34.49 34.49 0 01-3.71-8.45zM82.45 35.36L64.64 17.55a34.43 34.43 0 0117.81 17.81zm3.36 8.97L55.67 14.19a34.5 34.5 0 019.99 3.35l18.44 18.44a34.49 34.49 0 013.71 8.45zM80.52 75.17L24.83 19.48A34.5 34.5 0 0150 15.5c18.78 0 34 15.22 34 34a34.4 34.4 0 01-3.48 15.67zm-5.69 5.35A34.5 34.5 0 0150 84.5c-18.78 0-34-15.22-34-34a34.4 34.4 0 013.48-15.67L74.83 80.52z" fill="white"/></svg>
                Linear Integration
              </div>
              <div className="sai-section-label">Issue Tracking</div>
              <h2 className="sai-section-title">Issues linked.<br/>Progress tracked.</h2>
              <p className="sai-section-sub">SurgicalAI connects code changes directly to Linear issues. When the Surgeon applies a fix, the linked ticket moves. No manual status updates.</p>
              <div className="sai-integ-bullets">
                <div className="sai-integ-bullet">
                  <div className="sai-integ-bullet-icon">🎫</div>
                  <div>
                    <h4>Issue-linked edits</h4>
                    <p>Mention a Linear ticket in your prompt and SurgicalAI attaches the code change to that issue automatically.</p>
                  </div>
                </div>
                <div className="sai-integ-bullet">
                  <div className="sai-integ-bullet-icon">🔄</div>
                  <div>
                    <h4>Auto status updates</h4>
                    <p>When QA passes and a change is committed, the linked Linear issue moves from In Progress → In Review — no click required.</p>
                  </div>
                </div>
                <div className="sai-integ-bullet">
                  <div className="sai-integ-bullet-icon">🗂</div>
                  <div>
                    <h4>Ticket-to-code tracing</h4>
                    <p>Every surgical operation is logged against the ticket. Reviewers see exactly which lines changed and why.</p>
                  </div>
                </div>
              </div>
            </div>
            <div>
              <div className="sai-integ-mockup">
                <div className="sai-integ-titlebar">
                  <div className="sai-dot sai-dot-r"></div>
                  <div className="sai-dot sai-dot-y"></div>
                  <div className="sai-dot sai-dot-g"></div>
                  <span className="sai-integ-tbtitle">Linear — SurgicalAI Sprint</span>
                </div>
                <div className="sai-integ-body">
                  <div className="sai-integ-section-label">In Progress</div>
                  <div className="sai-integ-row active">
                    <div className="sai-integ-dot blue"></div>
                    <span style={{flex:1}}>SAI-42 · QA TS hard-fail + auto-heal</span>
                    <span className="sai-integ-badge-sm inprog">In Progress</span>
                  </div>
                  <div className="sai-integ-row active">
                    <div className="sai-integ-dot blue"></div>
                    <span style={{flex:1}}>SAI-43 · Surgeon SEARCH mismatch ValueError</span>
                    <span className="sai-integ-badge-sm inprog">In Progress</span>
                  </div>
                  <div className="sai-integ-section-divider"></div>
                  <div className="sai-integ-section-label">In Review</div>
                  <div className="sai-integ-row">
                    <div className="sai-integ-dot amber"></div>
                    <span style={{flex:1}}>SAI-38 · AsyncAnthropic 32K stream fix</span>
                    <span className="sai-integ-badge-sm review">In Review</span>
                  </div>
                  <div className="sai-integ-row">
                    <div className="sai-integ-dot amber"></div>
                    <span style={{flex:1}}>SAI-35 · Routing threshold 250 lines</span>
                    <span className="sai-integ-badge-sm review">In Review</span>
                  </div>
                  <div className="sai-integ-section-divider"></div>
                  <div className="sai-integ-section-label">Done</div>
                  <div className="sai-integ-row">
                    <div className="sai-integ-dot green"></div>
                    <span style={{flex:1}}>SAI-32 · Claude Surgeon model routing</span>
                    <span className="sai-integ-badge-sm done">Done</span>
                  </div>
                  <div className="sai-integ-row">
                    <div className="sai-integ-dot green"></div>
                    <span style={{flex:1}}>SAI-28 · Remove DELETE fast-path</span>
                    <span className="sai-integ-badge-sm done">Done</span>
                  </div>
                  <div className="sai-integ-row">
                    <div className="sai-integ-dot gray"></div>
                    <span style={{flex:1}}>SAI-27 · MermaidDiagram removal</span>
                    <span className="sai-integ-badge-sm done">Done</span>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* VERCEL INTEGRATION */}
      <section className="sai-section">
        <div className="sai-container">
          <div className="sai-integ-grid">
            <div>
              <div className="sai-integ-logo-badge">
                <svg width="20" height="20" viewBox="0 0 512 512" fill="var(--txt)"><path d="M256 48L496 464H16L256 48Z" /></svg>
                Vercel Integration
              </div>
              <div className="sai-section-label">Deployment Monitoring</div>
              <h2 className="sai-section-title">Deploy-aware.<br/>Error-ready.</h2>
              <p className="sai-section-sub">SurgicalAI connects to your Vercel account to monitor deployments in real time. When a build fails, error lines are extracted and surfaced instantly — no tab switching.</p>
              <div className="sai-integ-bullets">
                <div className="sai-integ-bullet">
                  <div className="sai-integ-bullet-icon">📦</div>
                  <div>
                    <h4>Project &amp; deployment dashboard</h4>
                    <p>Browse all Vercel projects with framework detection, deployment state, and live preview URLs — directly in the sidebar.</p>
                  </div>
                </div>
                <div className="sai-integ-bullet">
                  <div className="sai-integ-bullet-icon">📋</div>
                  <div>
                    <h4>Build log streaming</h4>
                    <p>Expand any deployment to read its full build log. Errors and warnings are highlighted — no need to leave your editor.</p>
                  </div>
                </div>
                <div className="sai-integ-bullet">
                  <div className="sai-integ-bullet-icon">🔴</div>
                  <div>
                    <h4>Live deploy watcher</h4>
                    <p>Active deployments are auto-detected and polled. When a build fails, SurgicalAI extracts the exact error lines so you can fix them in the next prompt.</p>
                  </div>
                </div>
              </div>
            </div>
            <div>
              <div className="sai-integ-mockup">
                <div className="sai-integ-titlebar">
                  <div className="sai-dot sai-dot-r"></div>
                  <div className="sai-dot sai-dot-y"></div>
                  <div className="sai-dot sai-dot-g"></div>
                  <span className="sai-integ-tbtitle">Vercel — Deployments</span>
                </div>
                <div className="sai-integ-body">
                  <div className="sai-integ-section-label">Production</div>
                  <div className="sai-integ-row active">
                    <div className="sai-integ-dot green"></div>
                    <span style={{flex:1}}>surgicalai.vercel.app</span>
                    <span className="sai-integ-badge-sm ready">Ready</span>
                  </div>
                  <div className="sai-integ-row active">
                    <div className="sai-integ-dot yellow"></div>
                    <span style={{flex:1}}>feat/landing-page</span>
                    <span className="sai-integ-badge-sm building">Building</span>
                  </div>
                  <div className="sai-integ-section-divider"></div>
                  <div className="sai-integ-section-label">Preview</div>
                  <div className="sai-integ-row">
                    <div className="sai-integ-dot green"></div>
                    <span style={{flex:1}}>fix-qa-autoheal.vercel.app</span>
                    <span className="sai-integ-badge-sm ready">Ready</span>
                  </div>
                  <div className="sai-integ-row">
                    <div className="sai-integ-dot green"></div>
                    <span style={{flex:1}}>pr-47-streaming.vercel.app</span>
                    <span className="sai-integ-badge-sm ready">Ready</span>
                  </div>
                  <div className="sai-integ-section-divider"></div>
                  <div className="sai-integ-section-label">Recent Failures</div>
                  <div className="sai-integ-row">
                    <div className="sai-integ-dot red"></div>
                    <span style={{flex:1}}>deploy-rollback-main</span>
                    <span className="sai-integ-badge-sm error">Failed</span>
                  </div>
                  <div className="sai-integ-section-divider"></div>
                  <div className="sai-integ-section-label">Framework</div>
                  <div className="sai-integ-row">
                    <div className="sai-integ-dot blue"></div>
                    <span style={{flex:1,fontFamily:'monospace',fontSize:'11px'}}>Next.js · React · TypeScript</span>
                    <span className="sai-integ-meta">Auto-detected</span>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* RAILWAY INTEGRATION */}
      <section className="sai-section" style={{background:'var(--bg2)'}}>
        <div className="sai-container">
          <div className="sai-integ-grid reverse">
            <div>
              <div className="sai-integ-logo-badge">
                <svg width="20" height="20" viewBox="0 0 32 32" fill="var(--txt)"><path d="M6.4 4h19.2c.3 0 .5.1.7.3l1.4 1.4c.2.2.3.4.3.7v19.2c0 .3-.1.5-.3.7l-1.4 1.4c-.2.2-.4.3-.7.3H6.4c-.3 0-.5-.1-.7-.3l-1.4-1.4c-.2-.2-.3-.4-.3-.7V6.4c0-.3.1-.5.3-.7l1.4-1.4c.2-.2.4-.3.7-.3zM8 10v2h16v-2H8zm0 5v2h16v-2H8zm0 5v2h12v-2H8z"/></svg>
                Railway Integration
              </div>
              <div className="sai-section-label">Infrastructure Monitoring</div>
              <h2 className="sai-section-title">Services tracked.<br/>Deploys watched.</h2>
              <p className="sai-section-sub">SurgicalAI connects to Railway via GraphQL to give you a live view of every project, service, and deployment — without leaving your editor.</p>
              <div className="sai-integ-bullets">
                <div className="sai-integ-bullet">
                  <div className="sai-integ-bullet-icon">🚂</div>
                  <div>
                    <h4>Multi-project overview</h4>
                    <p>See all Railway projects at a glance with service counts, environments, and latest deployment status — no dashboard hopping.</p>
                  </div>
                </div>
                <div className="sai-integ-bullet">
                  <div className="sai-integ-bullet-icon">⚙️</div>
                  <div>
                    <h4>Service-level deployments</h4>
                    <p>Drill into any project to view per-service deployment history with environment labels — production, staging, or custom.</p>
                  </div>
                </div>
                <div className="sai-integ-bullet">
                  <div className="sai-integ-bullet-icon">👁</div>
                  <div>
                    <h4>Live deploy watcher</h4>
                    <p>Active builds are auto-detected and polled. Failed or crashed deployments surface immediately with one-click links to the Railway dashboard.</p>
                  </div>
                </div>
              </div>
            </div>
            <div>
              <div className="sai-integ-mockup">
                <div className="sai-integ-titlebar">
                  <div className="sai-dot sai-dot-r"></div>
                  <div className="sai-dot sai-dot-y"></div>
                  <div className="sai-dot sai-dot-g"></div>
                  <span className="sai-integ-tbtitle">Railway — Projects</span>
                </div>
                <div className="sai-integ-body">
                  <div className="sai-integ-section-label">Projects</div>
                  <div className="sai-integ-row active">
                    <div className="sai-integ-dot green"></div>
                    <span style={{flex:1}}>surgicalai-api · 2 services</span>
                    <span className="sai-integ-badge-sm success">Success</span>
                  </div>
                  <div className="sai-integ-row active">
                    <div className="sai-integ-dot yellow"></div>
                    <span style={{flex:1}}>surgicalai-worker · 1 service</span>
                    <span className="sai-integ-badge-sm deploying">Deploying</span>
                  </div>
                  <div className="sai-integ-row">
                    <div className="sai-integ-dot green"></div>
                    <span style={{flex:1}}>surgicalai-tsc · 1 service</span>
                    <span className="sai-integ-badge-sm success">Success</span>
                  </div>
                  <div className="sai-integ-section-divider"></div>
                  <div className="sai-integ-section-label">Latest Deployments</div>
                  <div className="sai-integ-row active">
                    <div className="sai-integ-dot green"></div>
                    <span style={{flex:1}}>api-server · production</span>
                    <span className="sai-integ-meta">12m ago</span>
                  </div>
                  <div className="sai-integ-row">
                    <div className="sai-integ-dot green"></div>
                    <span style={{flex:1}}>tsc-service · production</span>
                    <span className="sai-integ-meta">14m ago</span>
                  </div>
                  <div className="sai-integ-row active">
                    <div className="sai-integ-dot yellow"></div>
                    <span style={{flex:1}}>worker · staging</span>
                    <span className="sai-integ-meta">just now</span>
                  </div>
                  <div className="sai-integ-section-divider"></div>
                  <div className="sai-integ-section-label">Failed</div>
                  <div className="sai-integ-row">
                    <div className="sai-integ-dot red"></div>
                    <span style={{flex:1}}>worker · production · v3.1.2</span>
                    <span className="sai-integ-badge-sm crashed">Crashed</span>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* COMPARE */}
      <section id="compare" className="sai-section">
        <div className="sai-container">
          <div className="sai-section-label" style={{marginBottom:'16px'}}>vs The alternatives</div>
          <h2 className="sai-section-title" style={{marginBottom:'12px'}}>What makes this different</h2>
          <p className="sai-section-sub" style={{marginBottom:'48px'}}>Most AI editors rewrite files blindly. SurgicalAI treats every file like a patient — diagnosed first, operated on second, checked out third.</p>
          <div className="sai-compare-grid">
            <div className="sai-compare-card">
              <div className="sai-compare-header"><h3>Standard AI editors</h3><span className="sai-compare-logo">Generic</span></div>
              <div className="sai-compare-list">
                <div className="sai-compare-item"><span className="chk no">✗</span><p><strong>Silent rewrites</strong> — whole file replaced, no diff, no visibility</p></div>
                <div className="sai-compare-item"><span className="chk no">✗</span><p><strong>No QA step</strong> — TypeScript errors discovered at runtime</p></div>
                <div className="sai-compare-item"><span className="chk no">✗</span><p><strong>Single model</strong> — planning and editing collapsed into one role</p></div>
                <div className="sai-compare-item"><span className="chk no">✗</span><p><strong>No auto-heal</strong> — failed edits require manual retry</p></div>
                <div className="sai-compare-item"><span className="chk no">✗</span><p><strong>No integrations</strong> — no GitHub PR, no ticket sync, no deploy monitoring</p></div>
              </div>
            </div>
            <div className="sai-compare-card ours">
              <div className="sai-compare-header"><h3>SurgicalAI</h3><span className="sai-compare-logo ours">SurgicalAI</span></div>
              <div className="sai-compare-list">
                <div className="sai-compare-item"><span className="chk yes">✓</span><p><strong>SEARCH/REPLACE diffs</strong> — exact lines changed, visible in stream</p></div>
                <div className="sai-compare-item"><span className="chk yes">✓</span><p><strong>TypeScript QA on every change</strong> — hard fail, not silent pass</p></div>
                <div className="sai-compare-item"><span className="chk yes">✓</span><p><strong>Architect + Surgeon</strong> — dedicated roles, clear separation</p></div>
                <div className="sai-compare-item"><span className="chk yes">✓</span><p><strong>3× auto-heal</strong> — Claude re-reads errors and retries automatically</p></div>
                <div className="sai-compare-item"><span className="chk yes">✓</span><p><strong>GitHub + Linear + Vercel + Railway</strong> — branch-aware PRs, ticket sync, deploy monitoring</p></div>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* TASKS */}
      <section className="sai-tasks-section">
        <div className="sai-tasks-wrap">
          <div className="sai-tasks-head">
            <div className="sai-tasks-pill">
              <span className="sai-tasks-pill-dot"></span>
              Task Generation
            </div>
            <h2 className="sai-section-title">Prompt to tasks,<br/>in seconds</h2>
            <p className="sai-section-sub">Describe what you want to build. SurgicalAI breaks it down into structured, prioritized tasks — ready to assign, track, and execute.</p>
          </div>
          <div className="sai-tasks-grid">
            <div>
              <div id="tasksMockup" className="sai-tasks-mockup">
                <div className="sai-tasks-titlebar">
                  <div className="sai-dot sai-dot-r"></div>
                  <div className="sai-dot sai-dot-y"></div>
                  <div className="sai-dot sai-dot-g"></div>
                  <span className="sai-tasks-tbtitle">SurgicalAI — Task Generator</span>
                </div>
                <div className="sai-tasks-prompt-bar">
                  <div className="sai-tasks-prompt-icon">✦</div>
                  <div className="sai-tasks-prompt-text"></div>
                </div>
                <div className="sai-tasks-body"></div>
                <div className="sai-tasks-summary">
                  <span className="sai-tasks-summary-badge">✦ 6 tasks generated</span>
                  <span style={{color:'var(--e-txt3)',fontSize:'11px'}}>Ready to assign · Auto-prioritized</span>
                </div>
              </div>
            </div>
            <div>
              <h3 style={{fontSize:'24px',fontWeight:800,letterSpacing:'-0.5px',color:'var(--txt)',marginBottom:'16px',lineHeight:1.2}}>Your prompt becomes<br/>a project plan</h3>
              <p style={{fontSize:'15px',color:'var(--txt2)',lineHeight:1.7,marginBottom:'8px'}}>Stop manually writing tickets. Describe the feature in natural language and let AI decompose it into actionable tasks with priorities, scopes, and dependencies.</p>
              <div className="sai-tasks-bullets">
                <div className="sai-tasks-bullet">
                  <div className="sai-tasks-bullet-icon">⚡</div>
                  <div>
                    <h4>Instant decomposition</h4>
                    <p>One prompt → multiple scoped tasks, each with a clear deliverable and priority level.</p>
                  </div>
                </div>
                <div className="sai-tasks-bullet">
                  <div className="sai-tasks-bullet-icon">🎯</div>
                  <div>
                    <h4>Smart prioritization</h4>
                    <p>Tasks are auto-ranked by dependency order and complexity — critical path items surface first.</p>
                  </div>
                </div>
                <div className="sai-tasks-bullet">
                  <div className="sai-tasks-bullet-icon">🔗</div>
                  <div>
                    <h4>Execute with one click</h4>
                    <p>Each generated task feeds directly into the Architect → Surgeon → QA pipeline. No copy-pasting.</p>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* MULTI-AGENT ORCHESTRATION */}
      <MultiAgentShowcase />

      {/* SUPPORTED MODELS */}
      <section id="models" className="sai-section sai-models" aria-labelledby="models-heading" tabIndex={-1}>
        <div className="sai-container">
          <div className="sai-models-head">
            <div className="sai-section-label">Supported models</div>
            <h2 id="models-heading" className="sai-section-title">
              <span className="sai-models-prompt">
                <span className="sai-models-prompt-mark" aria-hidden="true">&gt;</span>
                Your code.
                <span className="sai-models-prompt-caret" aria-hidden="true" />
              </span>{' '}
              <span className="sai-models-title-accent">Your choice of model.</span>
            </h2>
            <p className="sai-section-sub">Work with Claude, OpenAI, or Grok in the cloud, or run models on your own machine with Ollama.</p>
          </div>
          {/* Provider marks from https://github.com/lobehub/lobe-icons (Lobe Icons). */}
          <ul className="sai-models-grid" role="list">
            <li className="sai-models-card">
              <span className="sai-models-logo" aria-hidden="true">
                <svg width="26" height="26" viewBox="0 0 24 24" focusable="false">
                  <path fill="#D97757" d="M4.709 15.955l4.72-2.647.08-.23-.08-.128H9.2l-.79-.048-2.698-.073-2.339-.097-2.266-.122-.571-.121L0 11.784l.055-.352.48-.321.686.06 1.52.103 2.278.158 1.652.097 2.449.255h.389l.055-.157-.134-.098-.103-.097-2.358-1.596-2.552-1.688-1.336-.972-.724-.491-.364-.462-.158-1.008.656-.722.881.06.225.061.893.686 1.908 1.476 2.491 1.833.365.304.145-.103.019-.073-.164-.274-1.355-2.446-1.446-2.49-.644-1.032-.17-.619a2.97 2.97 0 01-.104-.729L6.283.134 6.696 0l.996.134.42.364.62 1.414 1.002 2.229 1.555 3.03.456.898.243.832.091.255h.158V9.01l.128-1.706.237-2.095.23-2.695.08-.76.376-.91.747-.492.584.28.48.685-.067.444-.286 1.851-.559 2.903-.364 1.942h.212l.243-.242.985-1.306 1.652-2.064.73-.82.85-.904.547-.431h1.033l.76 1.129-.34 1.166-1.064 1.347-.881 1.142-1.264 1.7-.79 1.36.073.11.188-.02 2.856-.606 1.543-.28 1.841-.315.833.388.091.395-.328.807-1.969.486-2.309.462-3.439.813-.042.03.049.061 1.549.146.662.036h1.622l3.02.225.79.522.474.638-.079.485-1.215.62-1.64-.389-3.829-.91-1.312-.329h-.182v.11l1.093 1.068 2.006 1.81 2.509 2.33.127.578-.322.455-.34-.049-2.205-1.657-.851-.747-1.926-1.62h-.128v.17l.444.649 2.345 3.521.122 1.08-.17.353-.608.213-.668-.122-1.374-1.925-1.415-2.167-1.143-1.943-.14.08-.674 7.254-.316.37-.729.28-.607-.461-.322-.747.322-1.476.389-1.924.315-1.53.286-1.9.17-.632-.012-.042-.14.018-1.434 1.967-2.18 2.945-1.726 1.845-.414.164-.717-.37.067-.662.401-.589 2.388-3.036 1.44-1.882.93-1.086-.006-.158h-.055L4.132 18.56l-1.13.146-.487-.456.061-.746.231-.243 1.908-1.312-.006.006z" />
                </svg>
              </span>
              <h3>Claude</h3>
              <p>Work with Anthropic’s Claude models on your codebase.</p>
              <span className="sai-models-type">Hosted</span>
            </li>
            <li className="sai-models-card">
              <span className="sai-models-logo" aria-hidden="true">
                <svg width="26" height="26" viewBox="0 0 24 24" fill="currentColor" fillRule="evenodd" focusable="false">
                  <path d="M9.205 8.658v-2.26c0-.19.072-.333.238-.428l4.543-2.616c.619-.357 1.356-.523 2.117-.523 2.854 0 4.662 2.212 4.662 4.566 0 .167 0 .357-.024.547l-4.71-2.759a.797.797 0 00-.856 0l-5.97 3.473zm10.609 8.8V12.06c0-.333-.143-.57-.429-.737l-5.97-3.473 1.95-1.118a.433.433 0 01.476 0l4.543 2.617c1.309.76 2.189 2.378 2.189 3.948 0 1.808-1.07 3.473-2.76 4.163zM7.802 12.703l-1.95-1.142c-.167-.095-.239-.238-.239-.428V5.899c0-2.545 1.95-4.472 4.591-4.472 1 0 1.927.333 2.712.928L8.23 5.067c-.285.166-.428.404-.428.737v6.898zM12 15.128l-2.795-1.57v-3.33L12 8.658l2.795 1.57v3.33L12 15.128zm1.796 7.23c-1 0-1.927-.332-2.712-.927l4.686-2.712c.285-.166.428-.404.428-.737v-6.898l1.974 1.142c.167.095.238.238.238.428v5.233c0 2.545-1.974 4.472-4.614 4.472zm-5.637-5.303l-4.544-2.617c-1.308-.761-2.188-2.378-2.188-3.948A4.482 4.482 0 014.21 6.327v5.423c0 .333.143.571.428.738l5.947 3.449-1.95 1.118a.432.432 0 01-.476 0zm-.262 3.9c-2.688 0-4.662-2.021-4.662-4.519 0-.19.024-.38.047-.57l4.686 2.71c.286.167.571.167.856 0l5.97-3.448v2.26c0 .19-.07.333-.237.428l-4.543 2.616c-.619.357-1.356.523-2.117.523zm5.899 2.83a5.947 5.947 0 005.827-4.756C22.287 18.339 24 15.84 24 13.296c0-1.665-.713-3.282-1.998-4.448.119-.5.19-.999.19-1.498 0-3.401-2.759-5.947-5.946-5.947-.642 0-1.26.095-1.88.31A5.962 5.962 0 0010.205 0a5.947 5.947 0 00-5.827 4.757C1.713 5.447 0 7.945 0 10.49c0 1.666.713 3.283 1.998 4.448-.119.5-.19 1-.19 1.499 0 3.401 2.759 5.946 5.946 5.946.642 0 1.26-.095 1.88-.309a5.96 5.96 0 004.162 1.713z" />
                </svg>
              </span>
              <h3>OpenAI</h3>
              <p>Bring OpenAI’s GPT models into your coding workflow.</p>
              <span className="sai-models-type">Hosted</span>
            </li>
            <li className="sai-models-card">
              <span className="sai-models-logo" aria-hidden="true">
                <svg width="26" height="26" viewBox="0 0 24 24" fill="currentColor" fillRule="evenodd" focusable="false">
                  <path d="M9.27 15.29l7.978-5.897c.391-.29.95-.177 1.137.272.98 2.369.542 5.215-1.41 7.169-1.951 1.954-4.667 2.382-7.149 1.406l-2.711 1.257c3.889 2.661 8.611 2.003 11.562-.953 2.341-2.344 3.066-5.539 2.388-8.42l.006.007c-.983-4.232.242-5.924 2.75-9.383.06-.082.12-.164.179-.248l-3.301 3.305v-.01L9.267 15.292M7.623 16.723c-2.792-2.67-2.31-6.801.071-9.184 1.761-1.763 4.647-2.483 7.166-1.425l2.705-1.25a7.808 7.808 0 00-1.829-1A8.975 8.975 0 005.984 5.83c-2.533 2.536-3.33 6.436-1.962 9.764 1.022 2.487-.653 4.246-2.34 6.022-.599.63-1.199 1.259-1.682 1.925l7.62-6.815" />
                </svg>
              </span>
              <h3>Grok</h3>
              <p>Use xAI’s Grok models for AI-assisted development.</p>
              <span className="sai-models-type">Hosted</span>
            </li>
            <li className="sai-models-card">
              <span className="sai-models-logo" aria-hidden="true">
                <svg width="28" height="28" viewBox="0 0 24 24" fill="currentColor" fillRule="evenodd" focusable="false">
                  <path d="M7.905 1.09c.216.085.411.225.588.41.295.306.544.744.734 1.263.191.522.315 1.1.362 1.68a5.054 5.054 0 012.049-.636l.051-.004c.87-.07 1.73.087 2.48.474.101.053.2.11.297.17.05-.569.172-1.134.36-1.644.19-.52.439-.957.733-1.264a1.67 1.67 0 01.589-.41c.257-.1.53-.118.796-.042.401.114.745.368 1.016.737.248.337.434.769.561 1.287.23.934.27 2.163.115 3.645l.053.04.026.019c.757.576 1.284 1.397 1.563 2.35.435 1.487.216 3.155-.534 4.088l-.018.021.002.003c.417.762.67 1.567.724 2.4l.002.03c.064 1.065-.2 2.137-.814 3.19l-.007.01.01.024c.472 1.157.62 2.322.438 3.486l-.006.039a.651.651 0 01-.747.536.648.648 0 01-.54-.742c.167-1.033.01-2.069-.48-3.123a.643.643 0 01.04-.617l.004-.006c.604-.924.854-1.83.8-2.72-.046-.779-.325-1.544-.8-2.273a.644.644 0 01.18-.886l.009-.006c.243-.159.467-.565.58-1.12a4.229 4.229 0 00-.095-1.974c-.205-.7-.58-1.284-1.105-1.683-.595-.454-1.383-.673-2.38-.61a.653.653 0 01-.632-.371c-.314-.665-.772-1.141-1.343-1.436a3.288 3.288 0 00-1.772-.332c-1.245.099-2.343.801-2.67 1.686a.652.652 0 01-.61.425c-1.067.002-1.893.252-2.497.703-.522.39-.878.935-1.066 1.588a4.07 4.07 0 00-.068 1.886c.112.558.331 1.02.582 1.269l.008.007c.212.207.257.53.109.785-.36.622-.629 1.549-.673 2.44-.05 1.018.186 1.902.719 2.536l.016.019a.643.643 0 01.095.69c-.576 1.236-.753 2.252-.562 3.052a.652.652 0 01-1.269.298c-.243-1.018-.078-2.184.473-3.498l.014-.035-.008-.012a4.339 4.339 0 01-.598-1.309l-.005-.019a5.764 5.764 0 01-.177-1.785c.044-.91.278-1.842.622-2.59l.012-.026-.002-.002c-.293-.418-.51-.953-.63-1.545l-.005-.024a5.352 5.352 0 01.093-2.49c.262-.915.777-1.701 1.536-2.269.06-.045.123-.09.186-.132-.159-1.493-.119-2.73.112-3.67.127-.518.314-.95.562-1.287.27-.368.614-.622 1.015-.737.266-.076.54-.059.797.042zm4.116 9.09c.936 0 1.8.313 2.446.855.63.527 1.005 1.235 1.005 1.94 0 .888-.406 1.58-1.133 2.022-.62.375-1.451.557-2.403.557-1.009 0-1.871-.259-2.493-.734-.617-.47-.963-1.13-.963-1.845 0-.707.398-1.417 1.056-1.946.668-.537 1.55-.849 2.485-.849zm0 .896a3.07 3.07 0 00-1.916.65c-.461.37-.722.835-.722 1.25 0 .428.21.829.61 1.134.455.347 1.124.548 1.943.548.799 0 1.473-.147 1.932-.426.463-.28.7-.686.7-1.257 0-.423-.246-.89-.683-1.256-.484-.405-1.14-.643-1.864-.643zm.662 1.21l.004.004c.12.151.095.37-.056.49l-.292.23v.446a.375.375 0 01-.376.373.375.375 0 01-.376-.373v-.46l-.271-.218a.347.347 0 01-.052-.49.353.353 0 01.494-.051l.215.172.22-.174a.353.353 0 01.49.051zm-5.04-1.919c.478 0 .867.39.867.871a.87.87 0 01-.868.871.87.87 0 01-.867-.87.87.87 0 01.867-.872zm8.706 0c.48 0 .868.39.868.871a.87.87 0 01-.868.871.87.87 0 01-.867-.87.87.87 0 01.867-.872zM7.44 2.3l-.003.002a.659.659 0 00-.285.238l-.005.006c-.138.189-.258.467-.348.832-.17.692-.216 1.631-.124 2.782.43-.128.899-.208 1.404-.237l.01-.001.019-.034c.046-.082.095-.161.148-.239.123-.771.022-1.692-.253-2.444-.134-.364-.297-.65-.453-.813a.628.628 0 00-.107-.09L7.44 2.3zm9.174.04l-.002.001a.628.628 0 00-.107.09c-.156.163-.32.45-.453.814-.29.794-.387 1.776-.23 2.572l.058.097.008.014h.03a5.184 5.184 0 011.466.212c.086-1.124.038-2.043-.128-2.722-.09-.365-.21-.643-.349-.832l-.004-.006a.659.659 0 00-.285-.239h-.004z" />
                </svg>
              </span>
              <h3>Ollama</h3>
              <p>Run compatible models locally on your own hardware.</p>
              <span className="sai-models-type" data-type="Local">Local</span>
            </li>
          </ul>
        </div>
      </section>

      {/* PRICING */}
      <section id="pricing" className="sai-section" style={{background:'var(--bg2)'}}>
        <div className="sai-container">
          <div style={{textAlign:'center',marginBottom:'64px'}}>
            <div className="sai-section-label">Pricing</div>
            <h2 className="sai-section-title">Simple, transparent pricing</h2>
            <p style={{fontSize:'16px',color:'var(--txt2)',maxWidth:'480px',margin:'0 auto',lineHeight:'1.7'}}>
              Two tiers aligned with Claude's model capabilities. Upgrade anytime — your files and sessions stay intact.
            </p>
          </div>
          {/* Stripe wiring: add onClick={() => stripeCheckout(priceId)} to buttons below */}
          <div className="sai-pricing-grid">

            {/* STARTER */}
            <div className="sai-pricing-card">
              <div className="sai-pricing-top">
                <div className="sai-pricing-tier">Starter</div>
                <div className="sai-pricing-price">
                  <sup>$</sup>100<sub>/mo</sub>
                </div>
                <p className="sai-pricing-desc">For individual developers and small teams getting started with AI-assisted editing.</p>
                <div className="sai-pricing-model sonnet">⚡ Claude Sonnet — Architect + Surgeon</div>
              </div>
              <div className="sai-pricing-divider"></div>
              <div className="sai-pricing-features">
                <div className="sai-pricing-feature"><span className="ck">✓</span><p><strong>Claude Sonnet</strong> for both Architect and Surgeon roles</p></div>
                <div className="sai-pricing-feature"><span className="ck">✓</span><p><strong>GitHub integration</strong> — branch-aware edits, PR creation</p></div>
                <div className="sai-pricing-feature"><span className="ck">✓</span><p><strong>Up to 5 files</strong> per session</p></div>
                <div className="sai-pricing-feature"><span className="ck">✓</span><p><strong>SEARCH/REPLACE</strong> precision editing</p></div>
                <div className="sai-pricing-feature"><span className="ck">✓</span><p><strong>QA auto-heal</strong> — 1 retry attempt on TS error</p></div>
                <div className="sai-pricing-feature"><span className="ck">✓</span><p><strong>Real-time streaming</strong> — all pipeline stages</p></div>
                <div className="sai-pricing-feature"><span className="ck">✓</span><p><strong>Standard support</strong></p></div>
                {/* Stripe: data-stripe-price-id="price_starter_monthly" */}
                <a href="/login" className="sai-pricing-cta starter-btn">Get Started</a>
              </div>
            </div>

            {/* PRO */}
            <div className="sai-pricing-card featured">
              <div className="sai-pricing-top">
                <div className="sai-pricing-popular">Most Powerful</div>
                <div className="sai-pricing-tier" style={{color:'var(--accent)'}}>Pro</div>
                <div className="sai-pricing-price">
                  <sup>$</sup>250<sub>/mo</sub>
                </div>
                <p className="sai-pricing-desc">For teams shipping fast. Maximum intelligence, unlimited scale, priority everything.</p>
                <div className="sai-pricing-model opus">🏛 Claude Opus — Architect + Surgeon</div>
              </div>
              <div className="sai-pricing-divider"></div>
              <div className="sai-pricing-features">
                <div className="sai-pricing-feature"><span className="ck">✓</span><p><strong>Claude Opus</strong> — Anthropic's most intelligent model for both roles</p></div>
                <div className="sai-pricing-feature"><span className="ck">✓</span><p><strong>GitHub + Linear + Vercel + Railway</strong> — full integration suite</p></div>
                <div className="sai-pricing-feature"><span className="ck">✓</span><p><strong>Unlimited files</strong> per session</p></div>
                <div className="sai-pricing-feature"><span className="ck">✓</span><p><strong>SEARCH/REPLACE + 32K direct rewrite</strong> for large files</p></div>
                <div className="sai-pricing-feature"><span className="ck">✓</span><p><strong>QA auto-heal</strong> — 3 retry attempts, fresh error + live file each time</p></div>
                <div className="sai-pricing-feature"><span className="ck">✓</span><p><strong>Priority queue</strong> at peak Anthropic traffic times</p></div>
                <div className="sai-pricing-feature"><span className="ck">✓</span><p><strong>Priority support</strong> — dedicated response SLA</p></div>
                {/* Stripe: data-stripe-price-id="price_pro_monthly" */}
                <a href="/login" className="sai-pricing-cta pro-btn">Get Pro</a>
              </div>
            </div>

          </div>
          <p className="sai-pricing-note">Prices shown exclude applicable tax. Both plans billed monthly. Cancel anytime.</p>
        </div>
      </section>

      {/* CTA */}
      <section className="sai-cta-section" id="contact">
        <div className="sai-cta-inner">
          {/* Left: copy */}
          <div className="sai-cta-copy">
            <h2>Ready to operate<br/>on your codebase?</h2>
            <p>SurgicalAI is in private access. Drop us a message and we'll get your team onboarded — usually within 24 hours.</p>
            <div className="sai-cta-detail">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2"><polyline points="20 6 9 17 4 12"/></svg>
              Surgical precision — no full-file rewrites
            </div>
            <div className="sai-cta-detail">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2"><polyline points="20 6 9 17 4 12"/></svg>
              GitHub + Linear + Vercel + Railway integrations included
            </div>
            <div className="sai-cta-detail">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2"><polyline points="20 6 9 17 4 12"/></svg>
              Claude Architect + Surgeon — zero GPT
            </div>
          </div>
          {/* Right: form card */}
          <div className="sai-form-card">
            {formSuccess ? (
              <div className="sai-form-success">
                <div className="sai-form-success-icon">
                  <svg width="36" height="36" viewBox="0 0 24 24" fill="none" stroke="#0fa876" strokeWidth="2.5"><circle cx="12" cy="12" r="10"/><polyline points="20 6 9 17 4 12"/></svg>
                </div>
                <h3>Message sent!</h3>
                <p>We got it. Expect a reply within 24 hours.</p>
                <button className="sai-form-reset" onClick={() => setFormSuccess(false)}>Send another message</button>
              </div>
            ) : (
              <form onSubmit={handleContactSubmit} className="sai-contact-form">
                <div className="sai-form-row-2">
                  <div className="sai-field">
                    <label htmlFor="cf-name">Your name</label>
                    <input id="cf-name" type="text" name="name" placeholder="Alex Johnson" required/>
                  </div>
                  <div className="sai-field">
                    <label htmlFor="cf-email">Work email</label>
                    <input id="cf-email" type="email" name="email" placeholder="alex@company.com" required/>
                  </div>
                </div>
                <div className="sai-field">
                  <label htmlFor="cf-team">Team size</label>
                  <input id="cf-team" type="text" name="team_size" placeholder="e.g. 5 engineers, mono-repo"/>
                </div>
                <div className="sai-field">
                  <label htmlFor="cf-msg">Tell us about your codebase</label>
                  <textarea id="cf-msg" name="message" placeholder="What stack are you on? What's the biggest pain point today?" rows={4} required/>
                </div>
                {formError && <p className="sai-form-error">{formError}</p>}
                <button type="submit" className="sai-form-submit" disabled={formSubmitting}>
                  {formSubmitting ? (
                    <span style={{display:'flex',alignItems:'center',gap:'8px'}}>
                      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" style={{animation:'spin 1s linear infinite'}}><circle cx="12" cy="12" r="10" strokeOpacity="0.25"/><path d="M12 2a10 10 0 0 1 10 10" stroke="currentColor"/></svg>
                      Sending…
                    </span>
                  ) : (
                    <>
                      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5"><line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/></svg>
                      Send Message
                    </>
                  )}
                </button>
              </form>
            )}
          </div>
        </div>
      </section>

      {/* FOOTER */}
      <footer className="sai-footer">
        <div style={{display:'flex',alignItems:'center',gap:'10px',fontSize:'15px',fontWeight:700,color:'var(--txt)'}}>
          <img src="/surgical-ai-logo.svg" alt="Surgical AI" width={102} height={30} />
        </div>
        <div className="sai-footer-links">
          <a href="#how-it-works">How it works</a>
          <a href="#features">Features</a>
          <a href="#integrations">Integrations</a>
          <a href="#pricing">Pricing</a>
          <a href="#compare">Compare</a>
          <a href="#contact">Contact</a>
        </div>
        <div>© 2026 SurgicalAI. All rights reserved.</div>
      </footer>
    </>
  );
}
