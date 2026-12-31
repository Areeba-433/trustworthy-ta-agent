import { useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { motion } from "framer-motion";
import {
  AlertCircle,
  ArrowLeft,
  Bot,
  FileText,
  Loader2,
  Lock,
  Send,
  Sparkles,
} from "lucide-react";
import Background from "../components/common/Background";
import Logo from "../components/common/Logo";
import {
  getCourse,
  getEnrolledCourse,
  getErrorMessage,
  isUnauthorized,
} from "../api/courses.js";
import { askTa } from "../api/ta.js";
import { listEnrolledResources, listResources } from "../api/resources.js";
import { userService } from "../services/user";
import "./courses.css";

const MAX_HISTORY = 6; // recent turns sent back for context

export default function TaChatPage() {
  const { courseId } = useParams();

  const [role, setRole] = useState(null);
  const [roleLoading, setRoleLoading] = useState(true);

  const [course, setCourse] = useState(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  const isStudent = String(role || "").toUpperCase() === "STUDENT";

  useEffect(() => {
    userService
      .getProfile()
      .then((res) => {
        const r = res.data?.role ?? res.data?.data?.role ?? null;
        setRole(r);
      })
      .catch(() => setRole(null))
      .finally(() => setRoleLoading(false));
  }, []);

  useEffect(() => {
    if (roleLoading) return;
    if (!courseId || !role) return;

    let cancelled = false;
    const fetcher = isStudent ? getEnrolledCourse : getCourse;

    fetcher(courseId)
      .then((data) => {
        if (!cancelled) setCourse(data);
      })
      .catch((err) => {
        if (cancelled) return;
        setError(
          isUnauthorized(err) ? "You are not logged in." : getErrorMessage(err)
        );
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [courseId, role, roleLoading, isStudent]);

  const ta = course?.ta;
  const taName = ta?.name || "your Teaching Assistant";

  // Access rule: teacher always (preview), student only when ACTIVE.
  const taActive = ta?.status === "ACTIVE";
  const canChat = !!ta && (taActive || !isStudent);

  return (
    <div className="min-h-screen px-4 py-12 relative">
      <Background />
      <div className="max-w-5xl mx-auto">
        <motion.div
          initial={{ opacity: 0, y: -20 }}
          animate={{ opacity: 1, y: 0 }}
          className="flex items-center justify-between mb-8"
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

        {loading && (
          <div className="flex items-center justify-center py-16">
            <motion.div
              animate={{ rotate: 360 }}
              transition={{ duration: 1, repeat: Infinity, ease: "linear" }}
              className="w-10 h-10 border-4 border-indigo-100 border-t-indigo-600 rounded-full"
            />
          </div>
        )}

        {error && (
          <div className="text-sm text-red-600 bg-red-50 border border-red-100 rounded-2xl px-5 py-4">
            {error}
          </div>
        )}

        {course && (
          <>
            <motion.div
              initial={{ opacity: 0, y: 20 }}
              animate={{ opacity: 1, y: 0 }}
              transition={{ delay: 0.05, duration: 0.4 }}
              className="mb-6"
            >
              <p className="text-xs text-slate-400 uppercase tracking-wide mb-1">
                {course.name}
              </p>
              <h1 className="font-heading text-3xl font-bold text-slate-800 flex items-center gap-3">
                <Bot className="w-7 h-7 text-indigo-500" />
                {taName}
              </h1>
              <p className="text-sm text-slate-500 mt-1">
                Ask about this course. Answers come only from the material your
                teacher uploaded, with sources you can check.
              </p>
            </motion.div>

            {/* No TA at all */}
            {!ta && (
              <motion.div
                initial={{ opacity: 0, y: 30 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ delay: 0.1, duration: 0.4 }}
                className="edu-card rounded-3xl p-10 text-center"
              >
                <div className="w-16 h-16 rounded-2xl bg-slate-50 border border-slate-200 flex items-center justify-center mx-auto mb-5">
                  <Bot className="w-8 h-8 text-slate-400" />
                </div>
                <h2 className="font-heading text-xl font-bold text-slate-800 mb-2">
                  No teaching assistant yet
                </h2>
                <p className="text-sm text-slate-500 max-w-md mx-auto">
                  Your teacher has not set up a teaching assistant for this
                  course yet.
                </p>
              </motion.div>
            )}

            {/* TA exists but not available, and viewer is a student */}
            {ta && !canChat && (
              <motion.div
                initial={{ opacity: 0, y: 30 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ delay: 0.1, duration: 0.4 }}
                className="edu-card rounded-3xl p-10 text-center"
              >
                <div className="w-16 h-16 rounded-2xl bg-amber-50 border border-amber-100 flex items-center justify-center mx-auto mb-5">
                  <Lock className="w-8 h-8 text-amber-500" />
                </div>
                <h2 className="font-heading text-xl font-bold text-slate-800 mb-2">
                  {ta.status === "INACTIVE"
                    ? "Assistant is turned off"
                    : "Assistant is not ready yet"}
                </h2>
                <p className="text-sm text-slate-500 max-w-md mx-auto leading-relaxed">
                  {ta.status === "INACTIVE"
                    ? "Your teacher has turned off the assistant for this course."
                    : "Your teacher is still setting up the teaching assistant. It will become available once activated."}
                </p>
              </motion.div>
            )}

            {/* Ready: the chat */}
            {canChat && (
              <ChatView
                courseId={courseId}
                taName={taName}
                isStudent={isStudent}
                taStatus={ta.status}
              />
            )}
          </>
        )}
      </div>
    </div>
  );
}

function ChatView({ courseId, taName, isStudent, taStatus }) {
  const [materials, setMaterials] = useState(null); // null = loading
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const threadRef = useRef(null);

  useEffect(() => {
    let cancelled = false;
    const load = isStudent ? listEnrolledResources : listResources;
    load(courseId)
      .then((rows) => {
        if (!cancelled) setMaterials(rows || []);
      })
      .catch(() => {
        if (!cancelled) setMaterials([]);
      });
    return () => {
      cancelled = true;
    };
  }, [courseId, isStudent]);

  useEffect(() => {
    threadRef.current?.scrollTo({
      top: threadRef.current.scrollHeight,
      behavior: "smooth",
    });
  }, [messages, sending]);

  async function send(text) {
    const question = (text ?? input).trim();
    if (!question || sending) return;
    const history = messages
      .filter((m) => !m.error)
      .slice(-MAX_HISTORY)
      .map((m) => ({ role: m.role, content: m.content }));

    setMessages((prev) => [...prev, { role: "user", content: question }]);
    setInput("");
    setSending(true);
    try {
      const data = await askTa(courseId, question, history);
      setMessages((prev) => [
        ...prev,
        {
          role: "assistant",
          content: data.answer,
          answered: data.answered,
          sources: data.sources || [],
        },
      ]);
    } catch (err) {
      setMessages((prev) => [
        ...prev,
        {
          role: "assistant",
          error: true,
          content: isUnauthorized(err)
            ? "Your session expired. Please log in again, then ask once more."
            : getErrorMessage(err),
        },
      ]);
    } finally {
      setSending(false);
    }
  }

  function onKeyDown(e) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  }

  const examples = [
    "Summarise the main ideas in the material.",
    "Explain this topic with an example.",
    "Give me a worked example from the notes.",
  ];

  return (
    <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
      {/* chat */}
      <section className="lg:col-span-2 edu-card rounded-3xl flex flex-col overflow-hidden">
        {!isStudent && taStatus !== "ACTIVE" && (
          <div className="bg-amber-50 border-b border-amber-100 px-5 py-2.5 text-xs text-amber-800 flex items-center gap-2">
            <AlertCircle className="w-4 h-4 shrink-0" />
            Preview mode — students can&apos;t see this yet (status:{" "}
            {taStatus.toLowerCase()}). Activate the assistant from the course
            page to make it live.
          </div>
        )}

        <div
          ref={threadRef}
          className="flex-1 overflow-y-auto px-5 py-6 space-y-4"
          style={{ maxHeight: "60vh", minHeight: "320px" }}
        >
          {messages.length === 0 && !sending && (
            <div className="text-center py-10">
              <div className="w-14 h-14 rounded-2xl bg-indigo-50 border border-indigo-100 flex items-center justify-center mx-auto mb-4">
                <Sparkles className="w-7 h-7 text-indigo-500" />
              </div>
              <p className="text-sm text-slate-600 font-medium">
                Ask {taName} anything about this course.
              </p>
              <p className="text-xs text-slate-400 mt-1 mb-5">
                Every answer is drawn from the uploaded material and shows its
                sources.
              </p>
              <div className="flex flex-wrap justify-center gap-2">
                {examples.map((ex) => (
                  <button
                    key={ex}
                    type="button"
                    onClick={() => send(ex)}
                    className="text-xs bg-white border border-slate-200 rounded-full px-3 py-1.5 text-slate-600 hover:border-indigo-300 hover:text-indigo-600 transition-colors"
                  >
                    {ex}
                  </button>
                ))}
              </div>
            </div>
          )}

          {messages.map((m, i) => (
            <Message key={i} message={m} />
          ))}

          {sending && (
            <div className="flex items-center gap-2 text-sm text-slate-500">
              <Bot className="w-5 h-5 text-indigo-400" />
              <span className="inline-flex items-center gap-1.5">
                <Loader2 className="w-4 h-4 animate-spin" /> Thinking…
              </span>
            </div>
          )}
        </div>

        <form
          onSubmit={(e) => {
            e.preventDefault();
            send();
          }}
          className="border-t border-slate-100 p-3 flex items-end gap-2"
        >
          <textarea
            rows={1}
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={onKeyDown}
            placeholder="Ask a question about the course…"
            className="flex-1 resize-none rounded-xl border border-slate-200 bg-white px-4 py-2.5 text-sm text-slate-800 focus:outline-none focus:ring-2 focus:ring-indigo-200 max-h-32"
          />
          <button
            type="submit"
            disabled={!input.trim() || sending}
            className="shrink-0 h-11 w-11 rounded-xl bg-gradient-to-r from-indigo-600 to-blue-600 text-white flex items-center justify-center shadow-lg shadow-indigo-500/25 disabled:opacity-40 disabled:cursor-not-allowed"
            aria-label="Send"
          >
            {sending ? (
              <Loader2 className="w-5 h-5 animate-spin" />
            ) : (
              <Send className="w-5 h-5" />
            )}
          </button>
        </form>
      </section>

      {/* materials */}
      <aside className="edu-card rounded-3xl p-5 h-fit">
        <h3 className="font-heading text-sm font-semibold text-slate-800 mb-1">
          Course material
        </h3>
        <p className="text-xs text-slate-500 mb-4">
          The assistant answers only from these files.
        </p>
        {materials === null ? (
          <div className="flex items-center gap-2 text-xs text-slate-400 py-4">
            <Loader2 className="w-4 h-4 animate-spin" /> Loading files…
          </div>
        ) : materials.length === 0 ? (
          <p className="text-xs text-slate-400 py-4">
            No files have been uploaded for this course yet.
          </p>
        ) : (
          <ul className="space-y-2">
            {materials.map((f) => (
              <li
                key={f.id}
                className="flex items-center gap-2.5 bg-white border border-slate-100 rounded-xl px-3 py-2"
              >
                <FileText className="w-4 h-4 text-slate-400 shrink-0" />
                <span
                  className="text-xs text-slate-700 truncate"
                  title={f.original_name}
                >
                  {f.original_name}
                </span>
              </li>
            ))}
          </ul>
        )}
      </aside>
    </div>
  );
}

function Message({ message }) {
  const isUser = message.role === "user";
  if (isUser) {
    return (
      <div className="flex justify-end">
        <div className="max-w-[80%] rounded-2xl rounded-br-sm bg-indigo-600 text-white px-4 py-2.5 text-sm whitespace-pre-wrap">
          {message.content}
        </div>
      </div>
    );
  }

  return (
    <div className="flex gap-2.5">
      <div className="w-8 h-8 rounded-xl bg-indigo-50 border border-indigo-100 flex items-center justify-center shrink-0">
        <Bot className="w-4 h-4 text-indigo-500" />
      </div>
      <div className="max-w-[85%]">
        <div
          className={`rounded-2xl rounded-tl-sm px-4 py-2.5 text-sm border ${
            message.error
              ? "bg-red-50 border-red-100 text-red-700"
              : message.answered === false
              ? "bg-amber-50 border-amber-100 text-amber-900"
              : "bg-white border-slate-100 text-slate-800"
          }`}
        >
          <RichText text={message.content} />
        </div>
        {message.sources?.length > 0 && (
          <div className="mt-1.5 flex flex-wrap gap-1.5">
            {message.sources.map((s) => (
              <span
                key={s.chunk_id}
                title={s.text?.slice(0, 500)}
                className="text-xs bg-indigo-50 text-indigo-700 border border-indigo-100 rounded-full px-2.5 py-0.5"
              >
                {s.cite}
                {s.heading || s.title ? ` · ${s.heading || s.title}` : ""}
              </span>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

// Renders an answer, turning ```fenced``` blocks into monospace code boxes that keep
// their line breaks and indentation. Prose keeps its newlines too.
function RichText({ text }) {
  if (!text) return null;
  const parts = [];
  const fence = /```[a-zA-Z0-9+#.-]*\n?([\s\S]*?)```/g;
  let last = 0;
  let key = 0;
  let m;
  while ((m = fence.exec(text)) !== null) {
    if (m.index > last) {
      parts.push(
        <span key={key++} className="whitespace-pre-wrap">
          {text.slice(last, m.index)}
        </span>
      );
    }
    parts.push(
      <pre
        key={key++}
        className="my-2 bg-slate-900 text-slate-100 rounded-xl p-3 text-xs overflow-x-auto whitespace-pre font-mono"
      >
        <code>{m[1].replace(/\n$/, "")}</code>
      </pre>
    );
    last = fence.lastIndex;
  }
  if (last < text.length) {
    parts.push(
      <span key={key++} className="whitespace-pre-wrap">
        {text.slice(last)}
      </span>
    );
  }
  return <>{parts}</>;
}
