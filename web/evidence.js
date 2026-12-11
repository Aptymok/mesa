const query=new URLSearchParams(location.search);
const input=document.getElementById("ref");
const statusNode=document.getElementById("status");
const output=document.getElementById("result");
if(query.get("reference")) input.value=query.get("reference");
function setStatus(message,kind){statusNode.textContent=message;statusNode.classList.toggle("is-good",kind==="good");statusNode.classList.toggle("is-error",kind==="error");}
async function inspectService(){
 const base=(window.MESA_CONFIG&&window.MESA_CONFIG.apiBaseUrl)||"";
 if(!base){setStatus("The public API address is not configured in this environment.", "error");return;}
 try{
  const response=await fetch((base.endsWith("/")?base.slice(0,-1):base)+"/health",{headers:{"Accept":"application/json"}});
  const health=await response.json();
  if(!response.ok)throw new Error("Health check returned HTTP "+response.status);
  const readiness=health.readiness||"not reported";
  const payments=health.production_payments_enabled===true?"enabled":"disabled";
  setStatus("API reachable · readiness "+readiness+" · production payments "+payments+". Public receipts appear only after an authorized publication.", "good");
 }catch(error){setStatus("The API health check failed: "+error.message,"error");}
}
document.getElementById("lookup").addEventListener("submit",async event=>{
 event.preventDefault();
 const reference=input.value.trim().toUpperCase();
 if(!/^MESA-[A-Z0-9]{8,32}$/.test(reference))return;
 const base=(window.MESA_CONFIG&&window.MESA_CONFIG.apiBaseUrl)||"";
 if(!base){setStatus("The public API address is not configured in this environment.","error");return;}
 setStatus("Looking for the published record…","");
 output.classList.add("hidden");
 try{
  const response=await fetch((base.endsWith("/")?base.slice(0,-1):base)+"/public/evidence/"+encodeURIComponent(reference),{headers:{"Accept":"application/json"}});
  const payload=await response.json().catch(()=>({}));
  if(response.status===404&&payload.error==="public_record_not_found")throw new Error("No published record exists for this reference, or its publication has been revoked.");
  if(!response.ok)throw new Error(payload.error||("The evidence service returned HTTP "+response.status+"."));
  if(payload.reference!==reference||payload.private_fields_included!==false)throw new Error("The returned record failed public-safety checks.");
  output.textContent=JSON.stringify(payload,null,2);
  output.classList.remove("hidden");
  setStatus("Record retrieved. Chain validity is limited to the recorded hash sequence; it does not independently prove external truth.","good");
 }catch(error){setStatus(error.message,"error");}
});
inspectService();
