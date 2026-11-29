import React, {useEffect, useState} from 'react';
import {createRoot} from 'react-dom/client';

const rubric = [
  ['root_cause', 'Root cause'], ['exploitation', 'Exploit explanation'],
  ['impact', 'Impact'], ['mitigation', 'Mitigation'], ['clarity', 'Clarity'],
];

const challengePath = ({id}) => '/c/' + encodeURIComponent(id);
const format = (value) => value.replaceAll('_', ' ');

function Badge({children, tone = ''}) {
  return <span className={'badge ' + tone}>{children}</span>;
}

function Action({path, children, primary = false}) {
  return <form method="post" action={path}><button className={primary ? 'primary' : ''}>{children}</button></form>;
}

function Notice({children}) {
  return children ? <p className="notice" role="status">{children}</p> : null;
}

function Layout({view, children}) {
  const teacher = view.user.role === 'teacher';
  const secondary = teacher ? 'dashboard' : 'profile';
  return <div className="shell">
    <header className="site-header"><div className="wrap header-inner">
      <a className="wordmark" href="/"><img className="mark" src="/assets/logo.svg" alt="" />flagloop</a>
      <nav aria-label="Main navigation">
        <a aria-current={['index', 'challenge'].includes(view.page) ? 'page' : undefined} href="/">Practice</a>
        <a aria-current={view.page === secondary ? 'page' : undefined} href={'/' + secondary}>{teacher ? 'Tutor dashboard' : 'Learning profile'}</a>
      </nav>
      <span className="identity"><span className="avatar" aria-hidden="true">{view.user.name.slice(0, 1).toUpperCase()}</span>{view.user.name}</span>
    </div></header>
    <main className="wrap">{children}</main>
  </div>;
}

function Home({challenges}) {
  return <>
    <section className="hero">
      <div className="hero-content"><h1>Today’s challenges</h1>
        <p>Work through a security challenge and get feedback on your writeup.</p>
      </div>
      <div className="hero-grid" aria-hidden="true"><span>&gt;_</span></div>
    </section>
    <div className="challenge-grid">
      {challenges.map(challenge => <article className="panel challenge-card" key={challenge.id}>
        <div className="badge-row"><Badge tone="good">Live</Badge>{challenge.tier && <Badge tone={challenge.tier}>{challenge.tier}</Badge>}</div>
        <h2>{challenge.name}</h2>
        {challenge.rationale && <p>{challenge.rationale}</p>}
        <a className="button primary" href={challengePath(challenge)}>View challenge</a>
      </article>)}
      {!challenges.length && <p className="panel muted">There’s no live challenge right now.</p>}
    </div>
  </>;
}

function Rubric({scores, comments}) {
  return <dl className="rubric">{rubric.filter(([key]) => key in scores).map(([key, label]) =>
    <div key={key}><dt>{label}<strong>{scores[key]} / 4</strong></dt>
      <dd><meter min="0" max="4" value={scores[key]} aria-label={label} />{comments && <p>{comments[key]}</p>}</dd></div>
  )}</dl>;
}

// Flag and hint buttons reload the page; the draft in this browser keeps the half-written writeup.
function loadDraft(key) {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function storeDraft(key, value) {
  try {
    if (value === null) localStorage.removeItem(key);
    else localStorage.setItem(key, value);
  } catch {
    // Without browser storage the draft only lives until the next reload.
  }
}

function WriteupForm({path, draftKey, template, draft, saved, onGiveUp}) {
  const [text, setText] = useState(() => draft ?? (saved ? template : loadDraft(draftKey) ?? template));
  useEffect(() => {
    if (saved) storeDraft(draftKey, null);
  }, [draftKey, saved]);
  function change(event) {
    setText(event.target.value);
    storeDraft(draftKey, event.target.value);
  }
  return <form className="field-stack" method="post" action={path + '/writeup'} encType="multipart/form-data">
    <label htmlFor="writeup">Your writeup</label>
    <textarea id="writeup" name="text" aria-describedby="writeup-guidance" maxLength={20000} required
              className="writeup" value={text} onChange={change} />
    <label htmlFor="solve">Your solve.py (optional, max 100 KB)</label>
    <input id="solve" name="solve" type="file" accept=".py" />
    <div className="actions">
      <button className="primary">Submit writeup</button>
      {onGiveUp && <button type="button" className="danger" onClick={onGiveUp}>I give up</button>}
    </div>
  </form>;
}

// First click: a nudge to keep going. Only the second, explicit click sends the give-up.
function KeepTrying({path, unlocked, hintCount, lineHintWaiting, onClose}) {
  const locked = hintCount - unlocked;
  return <div className="give-up" role="alertdialog" aria-labelledby="keep-trying">
    <h3 id="keep-trying">Wait, don’t give up yet</h3>
    {locked > 0 ? <>
      <p>You still have {locked} unused {locked === 1 ? 'hint' : 'hints'}.
        {lineHintWaiting && ' The last one shows the exact lines of code the exploit depends on.'}</p>
      <Action path={path + '/hints/' + (unlocked + 1)} primary>Unlock hint {unlocked + 1} and keep trying</Action>
    </> : <p>Read your hints again and test one small idea at a time. Getting stuck is part of the exercise.</p>}
    <div className="actions">
      <button type="button" onClick={onClose}>Keep trying</button>
      <form method="post" action={path + '/give-up'}>
        <input type="hidden" name="confirm" value="yes" />
        <button className="danger">Yes, show me the outline</button>
      </form>
    </div>
  </div>;
}

function Challenge({challenge, launch_url: launchUrl, has_task: hasTask, solved, hints, user,
                    hint_count: hintCount, writeups, message, demo_feedback: demoFeedback,
                    writeup_template: writeupTemplate, draft, writeup_saved: writeupSaved,
                    gave_up: gaveUp, outline, line_hint_waiting: lineHintWaiting}) {
  const path = challengePath(challenge);
  const [asking, setAsking] = useState(false);
  return <>
    <a className="breadcrumb" href="/">All challenges</a>
    <div className="page-heading">
      <div><div className="badge-row"><Badge tone={solved ? 'good' : ''}>{solved ? 'Solved' : 'In progress'}</Badge>
        {gaveUp && <Badge tone="hard">Gave up</Badge>}
        {challenge.tier && <Badge tone={challenge.tier}>{challenge.tier}</Badge>}</div><h1>{challenge.name}</h1></div>
      <a className="button primary" href={launchUrl} target="_blank" rel="noopener noreferrer">Start challenge</a>
    </div>
    <Notice>{message}</Notice>
    <div className="workspace">
      <section className="panel brief">
        <h2>Challenge brief</h2>
        {challenge.rationale && <p className="rationale"><strong>Why this challenge today</strong>{challenge.rationale}</p>}
        {hasTask ? <>
          <div className="actions"><a className="button" href={path + '/code.zip'}>Download code.zip</a>
            <a className="button" href={path + '/task'} target="_blank" rel="noopener noreferrer">Open task sheet</a></div>
          <iframe className="task" title="Task sheet" src={path + '/task'} sandbox="allow-same-origin allow-downloads" />
        </> : <p className="description">{challenge.description}</p>}
        {hintCount > 0 && <details open={hints.length > 0}><summary>Hints · {hints.length}/{hintCount} unlocked</summary>
          {hints.length > 0 && <ol>{hints.map((hint, index) => <li className="pre" key={index}>{hint}</li>)}</ol>}
          {hints.length < hintCount && <Action path={path + '/hints/' + (hints.length + 1)}>Unlock hint {hints.length + 1}</Action>}
        </details>}
      </section>
      <div className="stack">
        <section className="panel">
          <h2>Submit a flag</h2>
          <form className="field-stack" method="post" action={path + '/flag'}>
            <label htmlFor="flag">Your flag</label>
            <input id="flag" name="flag" placeholder="flagloop{...}" maxLength={100} required spellCheck={false} autoComplete="off" />
            <button className="primary">Check flag</button>
          </form>
        </section>
        <section className="panel">
          <h2>Writeup</h2>
          <p id="writeup-guidance">Answer each section in English. “Feedback and wishes” is not graded.</p>
          <WriteupForm path={path} draftKey={'flagloop.writeup.' + user.name + '.' + challenge.id}
                       template={writeupTemplate} draft={draft} saved={writeupSaved}
                       onGiveUp={solved || gaveUp ? null : () => setAsking(true)} />
          {asking && <KeepTrying path={path} unlocked={hints.length} hintCount={hintCount}
                                 lineHintWaiting={lineHintWaiting} onClose={() => setAsking(false)} />}
        </section>
      </div>
    </div>
    {outline && <section className="panel feedback-list">
      <h2>Solution outline</h2>
      <p className="pre">{outline}</p>
    </section>}
    {writeups.length > 0 && <section className="stack feedback-list" aria-label="Writeup feedback">
      {writeups.map(({id, grade}) => <article className="panel" key={id}>
        <h2>Writeup feedback</h2>
        {!grade ? <p>No feedback yet. <a href={path}>Check again</a></p> : grade.suspected_injection ?
          <p>Automated feedback is unavailable for this write-up.</p> : <Rubric scores={grade.scores} comments={grade.feedback} />}
      </article>)}
    </section>}
    {demoFeedback && <p className="muted">Local demo feedback is simulated.</p>}
  </>;
}

function Stats({items}) {
  return <dl className="stats">{items.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>;
}

function Topics({items, title, empty}) {
  return <section className="panel"><h2>{title}</h2>
    {items.length ? <ul>{items.map(item => <li key={item}>{item}</li>)}</ul> : <p className="muted">{empty}</p>}
  </section>;
}

function HistoryEntry({entry}) {
  const {challenge, stats} = entry;
  const path = '/history/' + encodeURIComponent(challenge.id);
  return <article className="panel">
    <div className="report-heading"><div>
      <div className="badge-row"><Badge tone={stats.solved ? 'good' : ''}>{stats.solved ? 'Solved' : 'Not solved'}</Badge>
        {entry.gave_up && <Badge tone="hard">Gave up</Badge>}
        {entry.finished && <Badge>Ended</Badge>}
        {challenge.tier && <Badge tone={challenge.tier}>{challenge.tier}</Badge>}</div>
      <h3>{challenge.name}</h3>
      <p>Last activity: {entry.date}</p>
    </div></div>
    <Stats items={[['Flag attempts', stats.flag_attempts], ['Hints used', stats.hints_unlocked], ['Writeups', stats.writeups]]} />
    <div className="actions" role="group" aria-label={'Downloads for ' + challenge.name}>
      <a className="button" href={path + '/code.zip'}>code.zip</a>
      <a className="button" href={path + '/task'}>Task description</a>
      {entry.finished && <a className="button" href={path + '/solve.py'}>Reference solve.py</a>}
      <a className="button" href={path + '/stats.json'}>Stats</a>
    </div>
    {!entry.finished && <p>The reference solve.py appears here once the challenge has ended.</p>}
    {entry.writeups.map(writeup => {
      const scores = writeup.grade && writeup.grade.scores;
      const file = path + '/writeups/' + encodeURIComponent(writeup.id);
      return <details key={writeup.id}>
        <summary>Writeup · {writeup.date} · {scores ? Object.values(scores).reduce((a, b) => a + b, 0) + ' / 20' : 'no score'}</summary>
        <div className="actions history-files">
          <a className="button" href={file + '.md'}>Writeup</a>
          {writeup.has_solve && <a className="button" href={file + '/solve.py'}>Your solve.py</a>}
        </div>
        {scores && <Rubric scores={scores} comments={writeup.grade.feedback} />}
      </details>;
    })}
  </article>;
}

function Profile({profile, history}) {
  return <>
    <div className="page-heading"><h1>Your learning profile</h1></div>
    <Stats items={[
      ['Graded writeups', profile.assessments], ['Reviewed automatically', profile.reviewed_assessments],
      ['Solved writeups', profile.solves],
    ]} />
    <div className="columns">
      <section className="panel"><h2>Rubric averages</h2>
        {profile.reviewed_assessments > 0 ? <Rubric scores={profile.rubric_avg} /> : <p className="muted">No rubric scores yet.</p>}
        <p className="muted">Writeups flagged for human review count toward totals. Averages and topic summaries use automatically reviewed writeups.</p>
      </section>
      <Topics items={profile.misconceptions} title="Topics to revisit" empty="No recurring misconceptions yet." />
    </div>
    <section className="stack history" aria-label="Your submissions">
      <h2>Your submissions</h2>
      {history.length ? history.map(entry => <HistoryEntry entry={entry} key={entry.challenge.id} />)
        : <p className="panel muted">Nothing handed in yet.</p>}
    </section>
  </>;
}

function ChallengeControls({challenge, category}) {
  const id = encodeURIComponent(challenge.id);
  const path = '/dashboard/control/' + id;
  if (category === 'ready_to_deploy') {
    return <Action path={challenge.status === 'stopped' ? path + '/start' : '/dashboard/start/' + id} primary>Start</Action>;
  }
  if (category === 'awaiting_approval') {
    return <Action path={'/dashboard/approve/' + id} primary>Approve</Action>;
  }
  if (category === 'deployed') {
    return <><Action path={path + '/restart'}>Reboot</Action><Action path={path + '/stop'}>Stop</Action>
      <Action path={path + '/end'}>End now</Action></>;
  }
  return challenge.status === 'live' ? <Action path={path + '/end'}>End now</Action> : null;
}

const challengeFilters = [
  ['all', 'All statuses'],
  ['awaiting_approval', 'Awaiting approval'],
  ['ready_to_deploy', 'Ready to deploy'],
  ['deployed', 'Deployed'],
  ['finished', 'Finished'],
];
const filterStorageKey = 'flagloop.dashboard.challengeStatus';

function savedChallengeFilter() {
  try {
    const saved = sessionStorage.getItem(filterStorageKey);
    return challengeFilters.some(([value]) => value === saved) ? saved : 'all';
  } catch {
    return 'all';
  }
}

function TutorDownloads({challenge}) {
  const path = '/dashboard/challenges/' + encodeURIComponent(challenge.id);
  return <div className="actions downloads" role="group" aria-label={'Downloads for ' + challenge.name}>
    <a className="button" href={path + '/code.zip'}>code.zip</a>
    <a className="button" href={path + '/solve.py'}>solve.py</a>
    <a className="button" href={path + '/task'}>Task description</a>
  </div>;
}

function Dashboard({rows, message, demo_feedback: demoFeedback}) {
  const [filter, setFilter] = useState(savedChallengeFilter);
  function changeFilter(event) {
    const value = event.target.value;
    setFilter(value);
    try {
      sessionStorage.setItem(filterStorageKey, value);
    } catch {
      // The filter still works on this page when browser storage is unavailable.
    }
  }
  const sorted = [...rows].sort((a, b) =>
    Number(b.category === 'awaiting_approval') - Number(a.category === 'awaiting_approval'));
  const visible = filter === 'all' ? sorted : sorted.filter(row => row.category === filter);
  return <>
    <div className="page-heading">
      <div><h1>Tutor dashboard</h1><p>Manage challenges and review cohort progress.</p></div>
      <div className="actions"><a className="button" href="/dashboard">Refresh</a><Action path="/dashboard/fast-forward" primary>Fast-forward day</Action></div>
    </div>
    <Notice>{message}</Notice>
    <div className="dashboard-filter">
      <label htmlFor="challenge-status">Challenge status</label>
      <select id="challenge-status" value={filter} onChange={changeFilter}>
        {challengeFilters.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select>
      <span role="status">{visible.length} of {rows.length} challenges</span>
    </div>
    <div className="stack">
      {!visible.length && <p className="panel muted">{rows.length ? 'No challenges match this status.' : 'No challenges to review yet.'}</p>}
      {visible.map(row => <article className="panel report" key={row.challenge.id}>
        <div className="report-heading">
          <div><div className="badge-row"><Badge tone={row.category === 'deployed' ? 'good' : ''}>{format(row.category || row.challenge.status)}</Badge>
            {row.challenge.tier && <Badge tone={row.challenge.tier}>{row.challenge.tier}</Badge>}</div>
            <h2>{row.challenge.name}</h2></div>
          <div className="actions"><ChallengeControls challenge={row.challenge} category={row.category} /></div>
        </div>
        {row.challenge.rationale && <p>{row.challenge.rationale}</p>}
        <TutorDownloads challenge={row.challenge} />
        <Stats items={[
          ['Participants', row.participants], ['Solves', row.solves],
          ['Flags generated (actors)', row.flags_generated + ' (' + row.flag_actors + ')'],
          ['Writeups', row.writeups], ['Writeups with flag', row.writeups_with_flag],
          ['Correct mitigation', row.writeups_with_correct_mitigation], ['Gave up', row.gave_up],
        ]} />
        <details><summary>Rubric and cohort details</summary>
          <div className="columns report-details">
            <section><h3>Rubric averages</h3><Rubric scores={row.rubric_avg} />
              <p>Foreign flags: {row.foreign_flags} · Hints unlocked: {row.hints_unlocked} · Injection reviews: {row.suspected_injections}</p>
            </section>
            <section><h3>Common misconceptions</h3>
              {row.misconceptions.length ? <ul>{row.misconceptions.map(item => <li key={item}>{item}</li>)}</ul> : <p className="muted">None recorded yet.</p>}
              <h3>Student feedback and wishes</h3>
              {row.wishes.length ? <ul>{row.wishes.map((wish, index) => <li className="pre" key={index}>{wish}</li>)}</ul> : <p className="muted">None yet.</p>}
              <h3>Knowledge gaps</h3><p>{row.teacher_summary || 'The daily run has yet to produce a summary.'}</p>
              {row.recommendation && <><h3>Next lesson</h3><p>{row.recommendation.topic} · {row.recommendation.notes}</p></>}
            </section>
          </div>
        </details>
      </article>)}
    </div>
    {demoFeedback && <p className="muted">Local demo feedback is simulated.</p>}
  </>;
}

const pages = {index: Home, challenge: Challenge, profile: Profile, dashboard: Dashboard};
const view = JSON.parse(document.getElementById('portal-data').textContent);
const Page = pages[view.page];
createRoot(document.getElementById('portal')).render(<Layout view={view}><Page {...view} /></Layout>);
