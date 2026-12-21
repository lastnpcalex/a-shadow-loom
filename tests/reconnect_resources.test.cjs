const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require('node:path').join(__dirname, '../static/chat.js'), 'utf8');
const start = source.indexOf('function connectWebSocket(');
const end = source.indexOf('\n}', start) + 2;

function functionSource(name, async = false) {
  const offset = source.indexOf(`${async ? 'async ' : ''}function ${name}(`);
  assert.ok(offset >= 0);
  return source.slice(offset, source.indexOf('\n}', offset) + 2);
}

test('retries preserve fresh owned HTTP status without retaining foreign or stale observations', () => {
  let now = 1000, currentOwner = true;
  class Clock extends Date { static now() { return now; } }
  const send = {dataset:{}, title:''};
  const State = {loomCursor:{thread_id:'thread'}, _followingGenId:7, _followingDraftMsgId:9};
  const context = vm.createContext({State, Date:Clock, streamingDiv:null,
    document:{getElementById:()=>send}, _disconnectedRunObservation:null,
    _sendOwnerIsCurrent:()=>currentOwner});
  vm.runInContext(functionSource('_showConnectionStatus'), context);
  const observed = () => vm.runInContext(`_showConnectionStatus('A turn is running',
    {observation:{owner:{},threadId:'thread',runId:7,draftId:9}})`, context);
  const retry = () => vm.runInContext("_showConnectionStatus('Connecting', {retry:true})", context);
  observed(); now += 9999; retry();
  assert.equal(send.title, 'A turn is running');
  now++; retry(); assert.equal(send.title, 'Connecting', '10 seconds expires reuse');
  observed(); now--; retry(); assert.equal(send.title, 'Connecting', 'backward clocks reject reuse');
  for (const field of ['thread', 'run', 'draft', 'owner']) {
    observed();
    if (field === 'thread') State.loomCursor.thread_id = 'different';
    if (field === 'run') State._followingGenId = 8;
    if (field === 'draft') State._followingDraftMsgId = 10;
    if (field === 'owner') currentOwner = false;
    retry(); assert.equal(send.title, 'Connecting', field);
    State.loomCursor.thread_id='thread'; State._followingGenId=7; State._followingDraftMsgId=9; currentOwner=true;
  }
  for (const status of ['', 'Sign-in expired', 'Server unavailable']) {
    observed();
    vm.runInContext(`_showConnectionStatus(${JSON.stringify(status)})`, context);
    retry(); assert.equal(send.title, 'Connecting', 'open/auth/error must discard the observation');
  }
});

test('late HTTP observations or errors cannot overwrite expiry, reconnect or navigation', async () => {
  for (const boundary of ['auth', 'open', 'navigation']) {
    for (const failure of [false, true]) {
      let currentOwner = true;
      const pending=[], statuses=[];
      const State={currentConvId:1, loomCursor:{thread_id:'thread'},
        _followingGenId:7, _followingDraftMsgId:9, ws:{readyState:3}};
      const context=vm.createContext({State, WebSocket:{OPEN:1}, _loomClientInstanceId:'client',
        _conversationLoadRequestSeq:0, _sendOwnerIsCurrent:()=>currentOwner,
        _sameConvId:(a,b)=>a===b, _sameMessageId:(a,b)=>a===b, _showConnectionStatus:text=>statuses.push(text),
        _disconnectedRunObservation:null,
        fetch:url=>new Promise((resolve,reject)=>pending.push(()=>failure ? reject(Error('offline')) : resolve({
          ok:true, json:async()=>url.includes('/api/generations') ? [{conv_id:1,draft_msg_id:9}] : {}})))});
      vm.runInContext(functionSource('_recoverDisconnectedMessages', true),context);
      const request=vm.runInContext('_recoverDisconnectedMessages()', context);
      if (boundary==='auth') State.ws._authExpired=true;
      if (boundary==='open') State.ws.readyState=1;
      if (boundary==='navigation') currentOwner=false;
      pending.forEach(finish=>finish());
      await assert.doesNotReject(request);
      assert.deepEqual(statuses, [], `${boundary}, failure=${failure}`);
    }
  }
});

test('HTTP recovery records the exact owner and checks active draft or thread before history', async () => {
  for (const [draftId, active, running] of [
    [9, [{conv_id:1,draft_msg_id:9}], true],
    [9, [{conv_id:2,draft_msg_id:9}], false],
    [null, [{conv_id:1,loom_thread_id:'thread'}], true],
    [null, [{conv_id:1,loom_thread_id:'sibling'}], false],
  ]) {
    const observations=[], reads=[];
    let history=0;
    const State={currentConvId:1,currentView:'chat',loomCursor:{thread_id:'thread'},
      _followingGenId:7,_followingDraftMsgId:draftId,_branchSwitchSeq:3,ws:{readyState:3}};
    const context=vm.createContext({State,WebSocket:{OPEN:1},_loomClientInstanceId:'client',
      _conversationLoadRequestSeq:2,_workspaceNavigationEpoch:4,
      _disconnectedHistoryCheck:{key:null,at:0,settled:false},
      _sameConvId:(a,b)=>a===b,_sameMessageId:(a,b)=>a===b,
      _showConnectionStatus:(text,{observation})=>observations.push({text,...observation}),
      _recoverIdleMessages:async options=>{history++; assert.equal(options.requireTerminal,true);
        assert.equal(options.transportIndependent,true); return false;},
      fetch:async url=>{reads.push(url); return {ok:true,json:async()=>url.includes('/api/generations')
        ? active : {cursor_id:1,revision:1,leaf_message_id:9}};},
    });
    vm.runInContext(functionSource('_sendOwnerIsCurrent'),context);
    vm.runInContext(functionSource('_recoverDisconnectedMessages',true),context);
    await vm.runInContext('_recoverDisconnectedMessages()',context);
    assert.equal(reads.length,2);
    assert.equal(observations.length,1);
    assert.deepEqual(JSON.parse(JSON.stringify(observations[0])), {
      text:running ? 'Live updates disconnected. A turn is running in this thread.'
        : 'Live updates disconnected. Checking saved replies.',
      owner:{convId:1,conversationSeq:2,branchSeq:3,navigationEpoch:4},
      threadId:'thread',runId:7,draftId,
    });
    assert.equal(history,running ? 0 : 1);
  }
});

test('scheduled recovery rejects late history errors and retires sibling reads', async () => {
  for (const phase of ['history', 'metadata']) {
    for (const boundary of ['unchanged', 'auth', 'open', 'navigation', 'thread', 'run', 'draft']) {
      const timers = new Map(), signals = [], warnings = [];
      let next = 0, rejectRead, historyStarted = false;
      const send = {dataset:{}, title:''};
      const State = {currentConvId:1, currentView:'chat', isStreaming:false,
        loomCursor:{thread_id:'thread'}, _followingGenId:7, _followingDraftMsgId:9,
        ws:{readyState:3}, _branchSwitchSeq:0};
      const context = vm.createContext({State, WebSocket:{OPEN:1}, AbortController,
        _loomClientInstanceId:'client', _conversationLoadRequestSeq:0, _workspaceNavigationEpoch:0,
        _disconnectedRecoveryTimer:null, _disconnectedRunObservation:null,
        _disconnectedHistoryCheck:{key:null, at:0, settled:false}, streamingDiv:null,
        _sameConvId:(a,b)=>a===b, _sameMessageId:(a,b)=>a===b,
        document:{hidden:false, getElementById:()=>send},
        console:{warn:message=>warnings.push(message)},
        setTimeout:(fn, delay)=>{const id=++next; timers.set(id,{fn,delay}); return id;},
        clearTimeout:id=>timers.delete(id),
        fetch:(url,{signal})=>{
          signals.push(signal);
          if (phase === 'metadata') return new Promise((resolve,reject)=>{
            if (url.includes('/cursor/')) rejectRead=reject;
            else signal.addEventListener('abort',()=>reject(Object.assign(Error('aborted'),{name:'AbortError'})));
          });
          return Promise.resolve({ok:true,json:async()=>url.includes('/api/generations') ? [] : {cursor_id:1,revision:1}});
        },
        _recoverIdleMessages:()=>{historyStarted=true; return new Promise((resolve,reject)=>{rejectRead=reject;});},
      });
      for (const [name, async] of [['_sendOwnerIsCurrent',false],['_showConnectionStatus',false],
        ['_recoverDisconnectedMessages',true],['_scheduleDisconnectedRecovery',false]]) {
        vm.runInContext(functionSource(name,async),context);
      }
      vm.runInContext('_scheduleDisconnectedRecovery(); _scheduleDisconnectedRecovery()',context);
      assert.equal(timers.size,1,'single recovery timer');
      const poll = [...timers.values()].find(timer=>timer.delay===3000);
      timers.clear();
      const completed = poll.fn();
      // Drain resolved metadata microtasks before failing the history read.
      for (let i=0;i<10 && !rejectRead;i++) await Promise.resolve();
      assert.equal(historyStarted,phase==='history');
      assert.equal(signals.length,2);
      vm.runInContext('_scheduleDisconnectedRecovery()',context);
      assert.equal([...timers.values()].filter(timer=>timer.delay===3000).length,0,'in-flight poll stays single-flight');
      if (boundary==='auth') {State.ws._authExpired=true; vm.runInContext("_showConnectionStatus('Sign-in expired')",context);}
      if (boundary==='open') {State.ws.readyState=1; vm.runInContext('_showConnectionStatus()',context);}
      if (boundary==='navigation') context._workspaceNavigationEpoch++;
      if (boundary==='thread') State.loomCursor.thread_id='other';
      if (boundary==='run') State._followingGenId=8;
      if (boundary==='draft') State._followingDraftMsgId=10;
      const previous = send.title;
      rejectRead(Error('controlled read failure'));
      await completed;
      assert.equal(send.title,boundary==='unchanged'
        ? 'Live updates disconnected. Server status unavailable.' : previous,`${phase}/${boundary}`);
      assert.ok(signals.every(signal=>signal.aborted),'sibling read is retired even on fast rejection');
      assert.equal([...timers.values()].filter(timer=>timer.delay===5000).length,0,'deadline retired');
      assert.equal([...timers.values()].filter(timer=>timer.delay===3000).length,
        ['auth','open'].includes(boundary) ? 0 : 1,'only eligible pages reschedule');
    }
  }
});

test('real history loader propagates recovery failures but preserves ordinary callers', async () => {
  for (const name of ['Error','AbortError']) {
    const statuses=[], logs=[];
    const State={currentConvId:1,currentView:'chat',messages:[],loomCursor:{thread_id:'thread'},
      _followingGenId:7,_followingDraftMsgId:9,ws:{readyState:3}};
    const context=vm.createContext({State,WebSocket:{OPEN:1},_loomClientInstanceId:'client',
      _conversationLoadRequestSeq:0,_queuedGeneration:null,
      _disconnectedHistoryCheck:{key:null,at:0,settled:false},
      _sameConvId:(a,b)=>a===b,_sameMessageId:(a,b)=>a===b,
      console:{warn:text=>logs.push(text),error:()=>{}},
      _showConnectionStatus:text=>statuses.push(text),
      _fetchCursorBranchMessages:async()=>{throw Object.assign(Error('history read failed'),{name});},
      fetch:async url=>({ok:true,json:async()=>url.includes('/api/generations') ? [] : {cursor_id:1,revision:1}}),
    });
    for (const [fn,async] of [['_sendOwnerIsCurrent',false],['loadMessages',true],
      ['_recoverIdleMessages',true],['_recoverDisconnectedMessages',true]]) {
      vm.runInContext(functionSource(fn,async),context);
    }
    assert.equal(await vm.runInContext('loadMessages(1)',context),false,'ordinary callers retain false-on-error');
    await vm.runInContext('_recoverDisconnectedMessages()',context);
    assert.equal(statuses.at(-1),'Live updates disconnected. Server status unavailable.',name);
    assert.equal(logs.length,name==='AbortError' ? 0 : 1);
  }
});

test('snapshot recovery refreshes metadata without rendering a hidden tree',async()=>{
  const offset=source.indexOf('async function _syncMessagesForStreaming(');
  const boundary=source.indexOf('\n}',offset)+2;
  let reads=0,renders=0,current=true;
  const context=vm.createContext({State:{currentView:'chat'},TREE:{},
    _fetchCursorBranchMessages:async()=>{reads++;return current;},renderTree:()=>{renders++;}});
  vm.runInContext(source.slice(offset,boundary),context);
  await vm.runInContext('_syncMessagesForStreaming(161)',context);
  assert.equal(reads,1);assert.equal(renders,0);
  context.State.currentView='tree';await vm.runInContext('_syncMessagesForStreaming(161)',context);
  assert.equal(renders,1);
  current=false;await vm.runInContext('_syncMessagesForStreaming(161)',context);
  assert.equal(renders,1,'stale branch read cannot repaint a tree');
});

test('rapid upgraded socket failures retain backoff and release worker URLs', () => {
  let now = 100000, scheduled, created = 0, revoked = 0, terminated = 0;
  const delays = [];
  class Socket {
    static OPEN = 1;
    readyState = 1;
    send() {}
    close() { this.readyState = 3; this.onclose?.({code:1000}); }
  }
  class Clock extends Date { static now() { return now; } }
  const State = {currentConvId:161, currentView:'chat', ws:null, isStreaming:false};
  const context = vm.createContext({State, WebSocket:Socket, Date:Clock,
    URLSearchParams, Blob, location:{protocol:'https:',host:'fixture.test'},
    URL:{createObjectURL:()=>{created++;return 'blob:fixture';}, revokeObjectURL:()=>revoked++},
    Worker:class {terminate(){terminated++;}}, console:{log(){},warn(){},error(){}},
    _wsReconnectTimer:null, _wsReconnectDelay:2000, _loomClientInstanceId:'fixture', _pendingLaunch:null,
    _sameConvId:(a,b)=>a===b, _sameMessageId:(a,b)=>a===b,
    _followedGenerationProbe:()=>({}), refreshAgentRuns:()=>{}, _flushPendingGenerate:()=>{},
    _scheduleDisconnectedRecovery:()=>{}, _checkPublicTransport:()=>{}, _showConnectionStatus:()=>{}, _reportPublicSocket:()=>{},
    setTimeout:(fn,delay)=>{scheduled=fn;delays.push(delay);return 1}, clearTimeout:()=>{},
  });
  vm.runInContext(source.slice(start,end), context);
  vm.runInContext('connectWebSocket(161)',context);
  for(let n=0;n<8;n++) {
    State.ws.onopen();
    now+=100;
    State.ws.close();
    scheduled();
  }
  assert.deepEqual(delays.filter(delay=>delay!==10000),[100,500,1000,2000,4000,8000,8000,8000]);
  assert.equal(created,revoked);
  assert.equal(terminated,created);
  State.ws.onopen();
  vm.runInContext('connectWebSocket(161)',context);
  assert.equal(terminated,created,'replacement must terminate its previous worker immediately');
});

test('pending handshakes have a deadline, recover over HTTP and ignore late close retries',()=>{
  const timers=new Map();let next=0,recovery=0;
  class Socket {
    static CONNECTING=0;static OPEN=1;
    readyState=0;
    close(){this.readyState=2;}
  }
  const State={currentConvId:161,currentView:'chat',ws:null,isStreaming:false};
  const context=vm.createContext({State,WebSocket:Socket,Date,URLSearchParams,location:{protocol:'https:',host:'fixture.test'},
    console:{log(){},warn(){},error(){}},_wsReconnectTimer:null,_loomClientInstanceId:'fixture',_pendingLaunch:null,
    _sameConvId:(a,b)=>a===b,_sameMessageId:(a,b)=>a===b,
    _scheduleDisconnectedRecovery:()=>recovery++, _reportPublicSocket:()=>{},_showConnectionStatus:()=>{},
    setTimeout:(fn,delay)=>{const id=++next;timers.set(id,{fn,delay});return id;},clearTimeout:id=>timers.delete(id)});
  vm.runInContext(source.slice(start,end),context);
  vm.runInContext('connectWebSocket(161)',context);
  const first=State.ws;
  assert.equal(recovery,1,'HTTP status starts while the handshake is pending');
  assert.equal(timers.get(first._handshakeTimer).delay,10000);
  timers.get(first._handshakeTimer).fn();
  assert.equal(first._replaced,true);
  const retry=vm.runInContext('_wsReconnectTimer',context);
  assert.equal(timers.get(retry).delay,500);
  const scheduledCount=next;
  first.onclose({code:1006,wasClean:false});
  assert.equal(next,scheduledCount,'late native close cannot schedule duplicate retries');
  timers.get(retry).fn();
  assert.notEqual(State.ws,first);
  assert.equal(State.ws._reconnectAttempt,1);
});
