import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { motion } from "framer-motion";
import toast from "react-hot-toast";
import {
  ArrowLeft,
  CheckCircle2,
  Clock,
  Copy,
  Eye,
  EyeOff,
  FileText,
  Lightbulb,
  Loader2,
  Printer,
  RotateCcw,
  Sparkles,
  Trash2,
  Upload,
  XCircle,
} from "lucide-react";
import { getCourse, getErrorMessage } from "../api/courses.js";
import { useAuth } from "../context/AuthContext.jsx";
import { deleteResource, listResources, processResource, uploadResource } from "../api/resources.js";
import { createQuiz, getQuiz, listQuizzes } from "../api/quizzes.js";
import Background from "../components/common/Background";
import Logo from "../components/common/Logo";
import "./courses.css";

const ACCEPT = ".pdf,.docx,.pptx,.txt,.md,.cpp,.h,.hpp,.mp3,.m4a,.wav";
const POLL_MS = 3000;
const MAX_INSTRUCTIONS = 1000;

const KINDS = [
  { value: "mcq", label: "Multiple choice", hint: "4 options, one correct" },
  { value: "true_false", label: "True / False", hint: "Statements to judge" },
  { value: "short_answer", label: "Short answer", hint: "Model answer + key points" },
  { value: "fill_blank", label: "Fill in the blank", hint: "One key term taken out" },
];
const KIND_LABEL = Object.fromEntries(KINDS.map((k) => [k.value, k.label]));
function kindLabel(request) {
  const ks = request.plan && request.plan.length
    ? request.plan.map((p) => p.kind)
    : request.kinds && request.kinds.length
      ? request.kinds
      : [request.kind];
  return ks.length > 1 ? "Mixed" : KIND_LABEL[ks[0]];
}
const DIFFICULTIES = [
  { value: "easy", label: "Easy", hint: "Recall facts and definitions" },
  { value: "medium", label: "Medium", hint: "Explain and apply" },
  { value: "hard", label: "Hard", hint: "Reason about code and examples" },
];

const FILE_STATUS = {
  UPLOADED: { label: "Waiting", style: "bg-slate-100 text-slate-600 border-slate-200", busy: true },
  PROCESSING: { label: "Processing", style: "bg-amber-50 text-amber-700 border-amber-200", busy: true },
  READY: { label: "Ready", style: "bg-emerald-50 text-emerald-700 border-emerald-200", busy: false },
  FAILED: { label: "Failed", style: "bg-red-50 text-red-600 border-red-200", busy: false },
};

function formatSeconds(seconds) {
  if (seconds == null) return "";
  const s = Math.round(seconds);
  return s < 60 ? `${s} s` : `${Math.floor(s / 60)} min ${String(s % 60).padStart(2, "0")} s`;
}

function formatSize(bytes) {
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function quizAsText(quiz, withAnswers) {
  const result = quiz.result;
  const lines = [`${kindLabel(quiz.request)} quiz: ${quiz.request.topic}`, ""];
  result.questions.forEach((q, i) => {
    lines.push(`${i + 1}. ${q.question}`);
    if (q.kind === "mcq") q.options.forEach((o, j) => lines.push(`   ${"ABCD"[j]}. ${o}`));
    if (q.kind === "true_false") lines.push("   True / False");
    if (withAnswers) {
      lines.push(`   Answer: ${q.answer}`);
      q.key_points.forEach((p) => lines.push(`   - ${p}`));
      if (q.explanation) lines.push(`   ${q.explanation}`);
      lines.push(`   Source: ${q.sources.map((s) => `${s.cite} (${s.heading || s.title})`).join("; ")}`);
    }
    lines.push("");
  });
  return lines.join("\n");
}

export default function QuizStudio() {
  const { courseId } = useParams();
  const fileInput = useRef(null);

  const [course, setCourse] = useState(null);
  const [files, setFiles] = useState([]);
  const [selected, setSelected] = useState([]);
  const [uploading, setUploading] = useState(null);
  const [dragging, setDragging] = useState(false);
  const [form, setForm] = useState({ topic: "", kinds: ["mcq"], counts: { mcq: 5 }, difficulty: "medium", instructions: "" });
  const [quiz, setQuiz] = useState(null);
  const [history, setHistory] = useState([]);
  const [starting, setStarting] = useState(false);
  const [showAnswers, setShowAnswers] = useState(true);
  const [now, setNow] = useState(Date.now());
  const [error, setError] = useState("");

  const readyFiles = useMemo(() => files.filter((f) => f.status === "READY"), [files]);
  const filesBusy = files.some((f) => FILE_STATUS[f.status]?.busy);
  const quizBusy = quiz && (quiz.status === "queued" || quiz.status === "generating");
  const lastSeconds = history.find((h) => h.status === "done" && h.llm_seconds)?.llm_seconds;

  const refreshFiles = useCallback(() => {
    return listResources(courseId)
      .then(setFiles)
      .catch((err) => setError(getErrorMessage(err)));
  }, [courseId]);

  const refreshHistory = useCallback(() => {
    return listQuizzes(courseId)
      .then(setHistory)
      .catch(() => {});
  }, [courseId]);

  useEffect(() => {
    getCourse(courseId)
      .then(setCourse)
      .catch((err) => setError(getErrorMessage(err)));
    refreshFiles();
    refreshHistory();
  }, [courseId, refreshFiles, refreshHistory]);

  // Files: ask again while any is waiting or processing.
  useEffect(() => {
    if (!filesBusy) return undefined;
    const timer = setInterval(refreshFiles, POLL_MS);
    return () => clearInterval(timer);
  }, [filesBusy, refreshFiles]);

  // The quiz: ask again until it is done or failed; a clock for the waiting time.
  useEffect(() => {
    if (!quizBusy) return undefined;
    const poll = setInterval(() => {
      getQuiz(courseId, quiz.id)
        .then((latest) => {
          setQuiz(latest);
          if (latest.status === "done") {
            toast.success("Your quiz is ready");
            refreshHistory();
          } else if (latest.status === "failed") {
            toast.error("The quiz could not be written");
            refreshHistory();
          }
        })
        .catch(() => {});
    }, POLL_MS);
    const clock = setInterval(() => setNow(Date.now()), 1000);
    return () => {
      clearInterval(poll);
      clearInterval(clock);
    };
  }, [quizBusy, quiz?.id, courseId, refreshHistory]);

  // Ticked files that are no longer ready (deleted, failed) drop out of the selection.
  useEffect(() => {
    setSelected((ids) => {
      const kept = ids.filter((id) => readyFiles.some((f) => f.id === id));
      return kept.length === ids.length ? ids : kept;
    });
  }, [readyFiles]);

  async function handleUpload(fileList) {
    const file = fileList?.[0];
    if (!file) return;
    setUploading({ name: file.name, percent: 0 });
    try {
      await uploadResource(courseId, file, (percent) => setUploading({ name: file.name, percent }));
      toast.success(`${file.name} uploaded. Processing has started.`);
      await refreshFiles();
    } catch (err) {
      toast.error(getErrorMessage(err));
    } finally {
      setUploading(null);
      if (fileInput.current) fileInput.current.value = "";
    }
  }

  async function handleRetry(file) {
    try {
      await processResource(courseId, file.id);
      toast.success(`Processing ${file.original_name} again`);
      await refreshFiles();
    } catch (err) {
      toast.error(getErrorMessage(err));
    }
  }

  async function handleDelete(file) {
    if (!window.confirm(`Delete ${file.original_name}? Quizzes can no longer use it.`)) return;
    try {
      await deleteResource(courseId, file.id);
      toast.success("File deleted");
      await refreshFiles();
    } catch (err) {
      toast.error(getErrorMessage(err));
    }
  }

  function toggleFile(id) {
    setSelected((ids) => (ids.includes(id) ? ids.filter((x) => x !== id) : [...ids, id]));
  }

  async function startQuiz(request) {
    setStarting(true);
    try {
      const job = await createQuiz(courseId, request);
      setQuiz(job);
      setNow(Date.now());
      refreshHistory();
    } catch (err) {
      toast.error(getErrorMessage(err));
    } finally {
      setStarting(false);
    }
  }

  function handleGenerate(event) {
    event.preventDefault();
    startQuiz({
      topic: form.topic,
      difficulty: form.difficulty,
      instructions: form.instructions,
      kind: form.kinds[0],
      plan: form.kinds.map((k) => ({ kind: k, count: form.counts[k] ?? 5 })),
      resource_ids: selected,
    });
  }

  async function openQuiz(id) {
    try {
      setQuiz(await getQuiz(courseId, id));
      window.scrollTo({ top: document.body.scrollHeight, behavior: "smooth" });
    } catch (err) {
      toast.error(getErrorMessage(err));
    }
  }

  async function copyQuiz() {
    try {
      await navigator.clipboard.writeText(quizAsText(quiz, showAnswers));
      toast.success(showAnswers ? "Quiz and answers copied" : "Quiz copied (no answers)");
    } catch {
      toast.error("Could not copy. Select the text instead.");
    }
  }

  const canGenerate = form.topic.trim().length >= 2 && readyFiles.length > 0 && !quizBusy && !starting;
  const elapsed = quiz ? Math.max(0, (now - new Date(quiz.created_at).getTime()) / 1000) : 0;

  return (
    <div className="min-h-screen px-4 py-12 relative">
      <Background />
      <div className="max-w-6xl mx-auto">
        <motion.div
          initial={{ opacity: 0, y: -20 }}
          animate={{ opacity: 1, y: 0 }}
          className="flex items-center justify-between mb-8 print:hidden"
        >
          <Logo size="sm" />
          <Link
            to={`/courses/${courseId}`}
            className="flex items-center gap-2 text-sm text-slate-500 hover:text-indigo-600 transition-colors bg-white border border-slate-200 px-4 py-2.5 rounded-xl shadow-sm"
          >
            <ArrowLeft className="w-4 h-4" />
            Back to course
          </Link>
        </motion.div>

        <div className="mb-6 print:hidden">
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 rounded-xl bg-indigo-50 border border-indigo-100 flex items-center justify-center">
              <Sparkles className="w-5 h-5 text-indigo-600" />
            </div>
            <div>
              <h1 className="font-heading text-2xl font-bold text-slate-800">Quiz studio</h1>
              <p className="text-sm text-slate-500">
                {course ? course.name : "Loading course..."} · questions come only from your files, with sources,
                written by a model on this computer
              </p>
            </div>
          </div>
        </div>

        {error && (
          <div className="mb-6 text-sm text-red-600 bg-red-50 border border-red-100 rounded-2xl px-5 py-4">{error}</div>
        )}

        <div className="grid grid-cols-1 lg:grid-cols-5 gap-6 print:hidden">
          {/* ---------------- files ---------------- */}
          <section className="lg:col-span-2 edu-card rounded-3xl p-6">
            <h2 className="font-heading text-lg font-semibold text-slate-800 mb-1">1. Course files</h2>
            <p className="text-xs text-slate-500 mb-4">
              Upload lecture slides, notes or book chapters. Tick the files the quiz should use; none ticked means all
              ready files.
            </p>

            <div
              role="button"
              tabIndex={0}
              onClick={() => !uploading && fileInput.current?.click()}
              onKeyDown={(e) => e.key === "Enter" && !uploading && fileInput.current?.click()}
              onDragOver={(e) => {
                e.preventDefault();
                setDragging(true);
              }}
              onDragLeave={() => setDragging(false)}
              onDrop={(e) => {
                e.preventDefault();
                setDragging(false);
                if (!uploading) handleUpload(e.dataTransfer.files);
              }}
              className={`border-2 border-dashed rounded-2xl px-4 py-6 text-center cursor-pointer transition-colors ${
                dragging ? "border-indigo-400 bg-indigo-50" : "border-slate-200 hover:border-indigo-300 bg-slate-50"
              }`}
            >
              <input
                ref={fileInput}
                type="file"
                accept={ACCEPT}
                className="hidden"
                onChange={(e) => handleUpload(e.target.files)}
              />
              {uploading ? (
                <div className="text-sm text-slate-600">
                  <Loader2 className="w-5 h-5 animate-spin mx-auto mb-2 text-indigo-600" />
                  Uploading {uploading.name}... {uploading.percent}%
                  <div className="mt-2 h-1.5 bg-slate-200 rounded-full overflow-hidden">
                    <div className="h-full bg-indigo-500 transition-all" style={{ width: `${uploading.percent}%` }} />
                  </div>
                </div>
              ) : (
                <div className="text-sm text-slate-600">
                  <Upload className="w-5 h-5 mx-auto mb-2 text-indigo-600" />
                  <span className="font-medium text-indigo-600">Choose a file</span> or drop it here
                  <p className="text-xs text-slate-400 mt-1">PDF, Word, PowerPoint, text, C++ code or audio</p>
                </div>
              )}
            </div>

            <ul className="mt-4 space-y-2">
              {files.length === 0 && <li className="text-sm text-slate-400 text-center py-4">No files yet.</li>}
              {files.map((file) => {
                const state = FILE_STATUS[file.status] || FILE_STATUS.UPLOADED;
                const ready = file.status === "READY";
                return (
                  <li key={file.id} className="bg-white border border-slate-100 rounded-xl px-3 py-2.5">
                    <div className="flex items-center gap-3">
                      <input
                        type="checkbox"
                        aria-label={`Use ${file.original_name}`}
                        disabled={!ready}
                        checked={selected.includes(file.id)}
                        onChange={() => toggleFile(file.id)}
                        className="w-4 h-4 accent-indigo-600 disabled:opacity-30"
                      />
                      <FileText className="w-4 h-4 text-slate-400 shrink-0" />
                      <div className="min-w-0 flex-1">
                        <p className="text-sm text-slate-800 truncate" title={file.original_name}>
                          {file.original_name}
                        </p>
                        <p className="text-xs text-slate-400">
                          {file.file_type} · {formatSize(file.size_bytes)}
                          {ready && file.chunk_count != null && ` · ${file.chunk_count} chunks`}
                        </p>
                      </div>
                      <span className={`text-xs border rounded-full px-2 py-0.5 flex items-center gap-1 ${state.style}`}>
                        {state.busy && <Loader2 className="w-3 h-3 animate-spin" />}
                        {state.label}
                      </span>
                      {(file.status === "FAILED" || file.status === "UPLOADED") && (
                        <button
                          type="button"
                          title="Process again"
                          onClick={() => handleRetry(file)}
                          className="text-slate-400 hover:text-indigo-600"
                        >
                          <RotateCcw className="w-4 h-4" />
                        </button>
                      )}
                      {file.status !== "PROCESSING" && (
                        <button
                          type="button"
                          title="Delete file"
                          onClick={() => handleDelete(file)}
                          className="text-slate-400 hover:text-red-600"
                        >
                          <Trash2 className="w-4 h-4" />
                        </button>
                      )}
                    </div>
                    {file.status_message && (
                      <p className={`text-xs mt-1.5 ${file.status === "FAILED" ? "text-red-600" : "text-amber-700"}`}>
                        {file.status_message}
                      </p>
                    )}
                  </li>
                );
              })}
            </ul>
          </section>

          {/* ---------------- the teacher's request ---------------- */}
          <form onSubmit={handleGenerate} className="lg:col-span-3 edu-card rounded-3xl p-6 courses-form">
            <h2 className="font-heading text-lg font-semibold text-slate-800 mb-4">2. Your quiz</h2>

            <label className="block text-sm font-medium text-slate-700 mb-1" htmlFor="quiz-topic">
              Topic
            </label>
            <input
              id="quiz-topic"
              value={form.topic}
              maxLength={200}
              onChange={(e) => setForm({ ...form, topic: e.target.value })}
              placeholder="e.g. pointers and dereferencing"
              className="w-full rounded-xl border border-slate-200 bg-white px-4 py-2.5 text-sm text-slate-800 focus:outline-none focus:ring-2 focus:ring-indigo-200"
            />

            <p className="block text-sm font-medium text-slate-700 mt-5 mb-2">Question types (pick one or more)</p>
            <div className="grid grid-cols-2 gap-2">
              {KINDS.map((kind) => (
                <button
                  type="button"
                  key={kind.value}
                  onClick={() => {
                    const on = form.kinds.includes(kind.value);
                    if (on && form.kinds.length === 1) return;
                    const kinds = on
                      ? form.kinds.filter((k) => k !== kind.value)
                      : [...form.kinds, kind.value];
                    const counts = { ...form.counts };
                    if (!on && counts[kind.value] == null) counts[kind.value] = 5;
                    setForm({ ...form, kinds, counts });
                  }}
                  className={`text-left rounded-xl border px-3 py-2.5 transition-colors ${
                    form.kinds.includes(kind.value)
                      ? "border-indigo-400 bg-indigo-50 ring-2 ring-indigo-100"
                      : "border-slate-200 bg-white hover:border-indigo-200"
                  }`}
                >
                  <span className="block text-sm font-medium text-slate-800">{kind.label}</span>
                  <span className="block text-xs text-slate-500">{kind.hint}</span>
                </button>
              ))}
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-5 mt-5">
              <div>
                <p className="block text-sm font-medium text-slate-700 mb-2">
                  Questions per type
                  <span className="text-slate-400">
                    {" "}· {form.kinds.reduce((sum, k) => sum + (form.counts[k] ?? 5), 0)} total
                  </span>
                </p>
                <div className="space-y-2">
                  {form.kinds.map((k) => (
                    <div key={k} className="flex items-center justify-between gap-3">
                      <span className="text-sm text-slate-700">{KIND_LABEL[k]}</span>
                      <input
                        type="number"
                        min={1}
                        max={15}
                        value={form.counts[k] ?? 5}
                        onChange={(e) =>
                          setForm({
                            ...form,
                            counts: { ...form.counts, [k]: Math.max(1, Math.min(15, Number(e.target.value) || 1)) },
                          })
                        }
                        className="w-16 rounded-lg border border-slate-200 px-2 py-1 text-sm text-slate-800 focus:outline-none focus:border-indigo-400"
                      />
                    </div>
                  ))}
                </div>
              </div>
              <div>
                <p className="block text-sm font-medium text-slate-700 mb-2">Difficulty</p>
                <div className="flex gap-2">
                  {DIFFICULTIES.map((level) => (
                    <button
                      type="button"
                      key={level.value}
                      title={level.hint}
                      onClick={() => setForm({ ...form, difficulty: level.value })}
                      className={`flex-1 rounded-xl border px-2 py-2 text-sm transition-colors ${
                        form.difficulty === level.value
                          ? "border-indigo-400 bg-indigo-50 text-indigo-700 font-medium"
                          : "border-slate-200 bg-white text-slate-600 hover:border-indigo-200"
                      }`}
                    >
                      {level.label}
                    </button>
                  ))}
                </div>
                <p className="text-xs text-slate-400 mt-1">
                  {DIFFICULTIES.find((d) => d.value === form.difficulty)?.hint}
                </p>
              </div>
            </div>

            <label className="block text-sm font-medium text-slate-700 mt-5 mb-1" htmlFor="quiz-instructions">
              Instructions for the quiz <span className="text-slate-400 font-normal">(optional)</span>
            </label>
            <textarea
              id="quiz-instructions"
              rows={4}
              maxLength={MAX_INSTRUCTIONS}
              value={form.instructions}
              onChange={(e) => setForm({ ...form, instructions: e.target.value })}
              placeholder="e.g. Focus on const pointers. Include one question with a short C++ code snippet. Use simple English."
              className="w-full rounded-xl border border-slate-200 bg-white px-4 py-2.5 text-sm text-slate-800 focus:outline-none focus:ring-2 focus:ring-indigo-200 resize-y"
            />
            <p className="text-xs text-slate-400 text-right">
              {form.instructions.length}/{MAX_INSTRUCTIONS}
            </p>

            <motion.button
              type="submit"
              disabled={!canGenerate}
              whileHover={canGenerate ? { scale: 1.01, y: -1 } : {}}
              whileTap={canGenerate ? { scale: 0.98 } : {}}
              className="mt-3 w-full py-3.5 rounded-xl font-semibold text-sm text-white bg-gradient-to-r from-indigo-600 to-blue-600 shadow-lg shadow-indigo-500/25 disabled:opacity-50 disabled:cursor-not-allowed flex items-center justify-center gap-2"
            >
              {starting || quizBusy ? <Loader2 className="w-4 h-4 animate-spin" /> : <Sparkles className="w-4 h-4" />}
              {quizBusy ? "Writing your quiz..." : "Generate quiz"}
            </motion.button>
            <p className="text-xs text-slate-400 mt-2 text-center">
              {readyFiles.length === 0
                ? "Upload a file and wait until it is ready."
                : `Uses ${selected.length || readyFiles.length} of ${readyFiles.length} ready file${
                    readyFiles.length === 1 ? "" : "s"
                  }.`}
              {lastSeconds ? ` The last quiz took the model ${formatSeconds(lastSeconds)}.` : ""}
            </p>
          </form>
        </div>

        {/* ---------------- the quiz ---------------- */}
        {quiz && (
          <section className="mt-6 edu-card rounded-3xl p-6 print:shadow-none print:border-0">
            {quizBusy && (
              <div className="text-center py-10">
                <Loader2 className="w-8 h-8 animate-spin mx-auto text-indigo-600" />
                <p className="mt-3 font-medium text-slate-800">
                  {quiz.status === "queued" ? "Waiting for the model..." : "The model is writing your quiz..."}
                </p>
                <p className="text-sm text-slate-500 mt-1 flex items-center justify-center gap-1">
                  <Clock className="w-4 h-4" /> {formatSeconds(elapsed)}
                  {lastSeconds ? ` · the last quiz took ${formatSeconds(lastSeconds)}` : ""}
                </p>
                <p className="text-xs text-slate-400 mt-2">You can stay on this page; the quiz appears here.</p>
              </div>
            )}

            {quiz.status === "failed" && (
              <div className="text-center py-8">
                <XCircle className="w-8 h-8 mx-auto text-red-500" />
                <p className="mt-3 text-sm text-red-600">{quiz.error}</p>
                <button
                  type="button"
                  onClick={() => startQuiz({ ...quiz.request, resource_ids: quiz.files.map((f) => f.id) })}
                  className="mt-4 text-sm bg-white border border-slate-200 rounded-xl px-4 py-2 hover:bg-slate-50"
                >
                  Try again
                </button>
              </div>
            )}

            {quiz.status === "done" && quiz.result && (
              <QuizResult quiz={quiz} course={course} showAnswers={showAnswers} setShowAnswers={setShowAnswers} onCopy={copyQuiz} />
            )}
          </section>
        )}

        {/* ---------------- earlier quizzes ---------------- */}
        {history.length > 0 && (
          <section className="mt-6 edu-card rounded-3xl p-6 print:hidden">
            <h2 className="font-heading text-lg font-semibold text-slate-800 mb-3">Earlier quizzes</h2>
            <ul className="divide-y divide-slate-100">
              {history.map((item) => (
                <li key={item.id} className="py-2.5 flex items-center gap-3">
                  <div className="min-w-0 flex-1">
                    <p className="text-sm text-slate-800 truncate">
                      {kindLabel(item.request)} · {item.request.topic}
                    </p>
                    <p className="text-xs text-slate-400">
                      {new Date(item.created_at).toLocaleString()} · {item.request.difficulty}
                      {item.kept != null && ` · ${item.kept} of ${item.request.count} questions`}
                      {item.llm_seconds ? ` · ${formatSeconds(item.llm_seconds)}` : ""}
                    </p>
                  </div>
                  <span className="text-xs text-slate-500">{item.status}</span>
                  {item.status === "done" && (
                    <button
                      type="button"
                      onClick={() => openQuiz(item.id)}
                      className="text-sm text-indigo-600 hover:underline"
                    >
                      Open
                    </button>
                  )}
                </li>
              ))}
            </ul>
          </section>
        )}
      </div>
    </div>
  );
}

function QuizResult({ quiz, course, showAnswers, setShowAnswers, onCopy }) {
  const { request, result } = quiz;
  const timings = result.timings || {};
  const { user } = useAuth();
  const who = user?.profile || user || {};
  const teacherName = [who.first_name, who.last_name].filter(Boolean).join(" ").trim();
  const [instructor, setInstructor] = useState("");
  useEffect(() => {
    if (teacherName) setInstructor((cur) => cur || teacherName);
  }, [teacherName]);
  const [examDate, setExamDate] = useState(new Date().toLocaleDateString());
  const [examNote, setExamNote] = useState("");
  const [edits, setEdits] = useState({});
  const setEdit = (i, field, value) => setEdits((prev) => ({ ...prev, [i]: { ...prev[i], [field]: value } }));
  const totalMarks = result.questions.reduce((sum, _q, i) => sum + (Number(edits[i]?.marks) || 0), 0);
  return (
    <div>
      <div className="flex flex-wrap items-start justify-between gap-3 mb-5 print:hidden">
        <div>
          <p className="text-xs text-slate-500">
            {result.questions.length} of {request.count} questions · {request.difficulty} · model {result.model} ·{" "}
            {formatSeconds(timings.llm_seconds)} · {timings.prompt_tokens} tokens in, {timings.output_tokens} out
          </p>
          {request.instructions && (
            <p className="text-xs text-slate-500 mt-1">
              <span className="font-medium">Generated with:</span> {request.instructions}
            </p>
          )}
        </div>
        <div className="flex gap-2 print:hidden">
          <button
            type="button"
            onClick={() => setShowAnswers(!showAnswers)}
            className="text-sm bg-white border border-slate-200 rounded-xl px-3 py-2 hover:bg-slate-50 flex items-center gap-1.5"
          >
            {showAnswers ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
            {showAnswers ? "Hide answers" : "Show answers"}
          </button>
          <button
            type="button"
            onClick={onCopy}
            className="text-sm bg-white border border-slate-200 rounded-xl px-3 py-2 hover:bg-slate-50 flex items-center gap-1.5"
          >
            <Copy className="w-4 h-4" /> Copy
          </button>
          <button
            type="button"
            onClick={() => window.print()}
            className="text-sm bg-white border border-slate-200 rounded-xl px-3 py-2 hover:bg-slate-50 flex items-center gap-1.5"
          >
            <Printer className="w-4 h-4" /> Print
          </button>
        </div>
      </div>

      <div className="border-b border-slate-300 pb-4 mb-5">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h2 className="font-heading text-lg font-bold text-slate-800">
            {course ? `${course.code ? course.code + ": " : ""}${course.name}` : "Quiz"}
          </h2>
          <span className="text-sm text-slate-700">
            Date:{" "}
            <input value={examDate} onChange={(e) => setExamDate(e.target.value)}
              className="border-b border-slate-300 bg-transparent focus:outline-none print:border-0" />
          </span>
        </div>
        <p className="text-sm text-slate-700 mt-2">
          Instructor:{" "}
          <input value={instructor} onChange={(e) => setInstructor(e.target.value)} placeholder="name"
            className="border-b border-slate-300 bg-transparent focus:outline-none print:border-0" />
        </p>
        <div className="flex flex-wrap gap-10 text-sm text-slate-700 mt-2">
          <span>Name: <span className="inline-block border-b border-slate-400 w-48">&nbsp;</span></span>
          <span>Roll No: <span className="inline-block border-b border-slate-400 w-32">&nbsp;</span></span>
        </div>
        {totalMarks > 0 && (
          <p className="text-sm font-medium text-slate-700 mt-2">Total marks: {totalMarks}</p>
        )}
        <textarea value={examNote} onChange={(e) => setExamNote(e.target.value)} rows={2}
          placeholder="Instructions for students (optional): time allowed, total marks, attempt all questions..."
          className="w-full text-sm text-slate-700 bg-transparent border border-slate-200 rounded-lg px-3 py-2 mt-3 print:hidden" />
        {examNote.trim() && (
          <p className="hidden print:block text-sm text-slate-700 whitespace-pre-wrap mt-2">{examNote}</p>
        )}
      </div>

      {result.questions.length === 0 && (
        <p className="text-sm text-slate-500">No question passed the checks. See the reasons below and try again.</p>
      )}

      <ol className="space-y-4">
        {result.questions.map((q, i) => (
          <QuestionCard
            key={i}
            number={i + 1}
            q={q}
            showAnswers={showAnswers}
            edit={edits[i] || {}}
            onEdit={(field, value) => setEdit(i, field, value)}
          />
        ))}
      </ol>

      {result.dropped.length > 0 && (
        <div className="mt-5 bg-amber-50 border border-amber-100 rounded-2xl px-4 py-3 print:hidden">
          <p className="text-sm font-medium text-amber-800 flex items-center gap-1.5">
            <Lightbulb className="w-4 h-4" /> Removed by the checks ({result.dropped.length})
          </p>
          <ul className="mt-1 text-xs text-amber-800 list-disc pl-5 space-y-0.5">
            {result.dropped.map((reason, i) => (
              <li key={i}>{reason}</li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

function QuestionCard({ number, q, showAnswers, edit, onEdit }) {
  const correct = (value) => showAnswers && value === q.answer;
  return (
    <li className="bg-white border border-slate-100 rounded-2xl p-4 break-inside-avoid">
      <div className="flex items-start justify-between gap-3">
        <p className="text-sm font-medium text-slate-800 flex-1">
          <span className="text-indigo-600 mr-1">{number}.</span>
          {q.kind === "fill_blank" ? (
            <Blank sentence={q.question} />
          ) : (
            <span
              contentEditable
              suppressContentEditableWarning
              onBlur={(e) => onEdit("question", e.currentTarget.textContent)}
              className="rounded px-0.5 outline-none focus:bg-amber-50 print:focus:bg-transparent"
            >
              {edit.question ?? q.question}
            </span>
          )}
        </p>
        <span className="text-xs text-slate-500 whitespace-nowrap print:text-slate-700">
          (
          <input
            type="text"
            value={edit.marks ?? ""}
            onChange={(e) => onEdit("marks", e.target.value)}
            placeholder="—"
            className="w-7 text-center border-b border-slate-300 bg-transparent focus:outline-none print:border-0"
          />{" "}
          marks)
        </span>
      </div>

      {q.kind === "mcq" && (
        <ul className="mt-3 space-y-1.5">
          {q.options.map((option, j) => {
            const letter = "ABCD"[j];
            return (
              <li
                key={letter}
                className={`text-sm rounded-xl border px-3 py-2 flex items-start gap-2 ${
                  correct(letter) ? "border-emerald-300 bg-emerald-50 text-emerald-800" : "border-slate-100 text-slate-700"
                }`}
              >
                <span className="font-semibold w-4 shrink-0">{letter}</span>
                <span className="flex-1">{option}</span>
                {correct(letter) && <CheckCircle2 className="w-4 h-4 shrink-0" />}
              </li>
            );
          })}
        </ul>
      )}

      {q.kind === "true_false" && (
        <div className="mt-3 flex gap-2">
          {q.options.map((option) => (
            <span
              key={option}
              className={`text-sm rounded-xl border px-4 py-1.5 ${
                correct(option) ? "border-emerald-300 bg-emerald-50 text-emerald-800 font-medium" : "border-slate-200 text-slate-600"
              }`}
            >
              {option}
            </span>
          ))}
        </div>
      )}

      {showAnswers && q.kind === "fill_blank" && (
        <p className="mt-2 text-sm text-emerald-800">
          <span className="font-medium">Answer:</span> {q.answer}
        </p>
      )}

      {showAnswers && q.kind === "short_answer" && (
        <div className="mt-3 bg-emerald-50 border border-emerald-100 rounded-xl px-3 py-2 text-sm text-emerald-900">
          <p>
            <span className="font-medium">Model answer:</span> {q.answer}
          </p>
          {q.key_points.length > 0 && (
            <ul className="mt-1 list-disc pl-5 text-xs space-y-0.5">
              {q.key_points.map((point, j) => (
                <li key={j}>{point}</li>
              ))}
            </ul>
          )}
        </div>
      )}

      {showAnswers && q.explanation && <p className="mt-2 text-xs text-slate-500">{q.explanation}</p>}

      {showAnswers && (
        <div className="mt-3 flex flex-wrap gap-1.5">
          {q.sources.map((source) => (
            <span
              key={source.chunk_id}
              title={source.text.slice(0, 500)}
              className="text-xs bg-indigo-50 text-indigo-700 border border-indigo-100 rounded-full px-2.5 py-0.5"
            >
              {source.cite} · {source.heading || source.title}
            </span>
          ))}
        </div>
      )}
    </li>
  );
}

function Blank({ sentence }) {
  const [before, ...rest] = sentence.split("____");
  return (
    <>
      {before}
      <span className="inline-block min-w-16 border-b-2 border-slate-400 mx-1">&nbsp;</span>
      {rest.join("____")}
    </>
  );
}
