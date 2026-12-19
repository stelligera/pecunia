'use strict';

// A deadline ends our wait, not the underlying release. Keep ownership on failure; browser closure and finally
// the external Windows Job supervisor provide escalation. Never report a timed-out release as collected.
const CLEANUP_MS = 5000;
async function cleanupWithin(operation, label, milliseconds = CLEANUP_MS) {
  let timer;
  try {
    return await Promise.race([Promise.resolve().then(operation), new Promise((resolve,reject) => {
      timer=setTimeout(()=>reject(Object.assign(new Error(label+' release is unconfirmed'),
        {code:'test.cleanup_unconfirmed',resource:label})),milliseconds);
    })]);
  } finally { clearTimeout(timer); }
}
function describeFailure(error, seen = new Set()) {
  if (!error) return null;
  const record={name:error.name,message:error.message,code:error.code,resource:error.resource};
  if (seen.has(error)) return {...record,repeated:true};
  seen.add(error);
  if (error.cause) record.cause=describeFailure(error.cause,seen);
  if (Array.isArray(error.errors)) record.errors=error.errors.map(item=>describeFailure(item,seen));
  return record;
}
module.exports = {cleanupWithin, CLEANUP_MS, describeFailure};
