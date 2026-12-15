// Same logic as themeBootScript() in @jpkell/ui. Change "ai-debate" to the app id.
try{var a="ai-debate",c=JSON.parse(localStorage.getItem("suite-theme:"+a)||"null"),e=document.documentElement;e.dataset.app=a;if(c){e.dataset.theme=c.theme;e.dataset.density=c.density;if(c.mode!=="system")e.dataset.mode=c.mode}}catch(_){}
