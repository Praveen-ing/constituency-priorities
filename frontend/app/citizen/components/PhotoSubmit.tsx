"use client";

import { useState, useRef, ChangeEvent } from "react";
import { Camera, ArrowLeft, Upload, CheckCircle2, Loader2, AlertCircle } from "lucide-react";
import QualityWarning from "./QualityWarning";

interface Props {
  lang: string;
  onBack: () => void;
  onSubmitted: (id: string) => void;
  apiBase: string;
  userId?: string;
}

interface ImageAnalysisResult {
  theme: string;
  urgency: number;
  urgencyLabel: "Critical" | "High" | "Medium" | "Low";
  description: string;
  facility_type?: string | null;
  issue_summary: string;
  ai_used: boolean;
  fallback_reason?: string | null;
}

type AnalysisState = "idle" | "preview" | "analyzing" | "analyzed" | "submitting";

function formatUrgencyLabel(urgency: number): "Critical" | "High" | "Medium" | "Low" {
  if (urgency >= 0.85) return "Critical";
  if (urgency >= 0.65) return "High";
  if (urgency >= 0.4) return "Medium";
  return "Low";
}

function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onloadend = () => resolve(reader.result as string);
    reader.onerror = () => reject(new Error("Failed to read image file"));
    reader.readAsDataURL(file);
  });
}

export default function PhotoSubmit({ lang, onBack, onSubmitted, apiBase, userId }: Props) {
  const [state, setState] = useState<AnalysisState>("idle");
  const [imageUrl, setImageUrl] = useState<string | null>(null);
  const [imageFile, setImageFile] = useState<File | null>(null);
  const [imageBase64, setImageBase64] = useState<string | null>(null);
  const [analysis, setAnalysis] = useState<ImageAnalysisResult | null>(null);
  const [qualityCheck, setQualityCheck] = useState<{ score: number; suggestions: string[] } | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  const t = {
    title: lang === "hi" ? "फ़ोटो से रिपोर्ट" : lang === "te" ? "ఫోటో ద్వారా నివేదించండి" : "Report via Photo",
    drag: lang === "hi" ? "फ़ोटो यहाँ खींचें या क्लिक करें" : lang === "te" ? "ఫోటో ఇక్కడ లాగండి లేదా క్లిక్ చేయండి" : "Drag photo here or click to upload",
    analyze: lang === "hi" ? "AI से विश्लेषण करें" : lang === "te" ? "AI తో విశ్లేషించండి" : "Analyze with AI",
    submit: lang === "hi" ? "जमा करें" : lang === "te" ? "సమర్పించు" : "Submit Report",
    analyzing: lang === "hi" ? "AI विश्लेषण कर रहा है..." : lang === "te" ? "AI విశ్లేషిస్తోంది..." : "AI is analyzing your photo...",
  };

  const handleFile = (file: File) => {
    setImageFile(file);
    setImageBase64(null);
    setImageUrl(URL.createObjectURL(file));
    setState("preview");
  };

  const handleInputChange = (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (file) handleFile(file);
  };

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault();
    const file = e.dataTransfer.files?.[0];
    if (file && file.type.startsWith("image/")) handleFile(file);
  };

  const runAnalysis = async () => {
    if (!imageFile) return;
    setState("analyzing");

    let qualityData: { score: number; suggestions: string[] } | null = null;
    try {
      const base64Img = await fileToBase64(imageFile);
      setImageBase64(base64Img);

      const analyzeRes = await fetch(`${apiBase}/submissions/analyze-image`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          content: base64Img,
          original_language: lang === "hi" ? "hi-IN" : lang === "te" ? "te-IN" : "en-IN",
        }),
      });

      if (!analyzeRes.ok) {
        throw new Error(`Image analysis failed (${analyzeRes.status})`);
      }

      const analyzed = await analyzeRes.json();
      const urgencyScore = typeof analyzed.urgency === "number" ? analyzed.urgency : 0.3;

      if (analyzed.ai_used) {
        try {
          const checkRes = await fetch(`${apiBase}/submissions/quality-check`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              media_type: "text",
              content: analyzed.issue_summary || analyzed.description || "",
              original_language: lang,
            }),
          });
          if (checkRes.ok) {
            qualityData = await checkRes.json();
          }
        } catch (err) {
          console.warn("Quality check failed", err);
        }
      }

      setAnalysis({
        theme: String(analyzed.theme || "other").replace(/_/g, " "),
        urgency: urgencyScore,
        urgencyLabel: formatUrgencyLabel(urgencyScore),
        description: analyzed.description || "",
        facility_type: analyzed.facility_type ?? null,
        issue_summary: analyzed.issue_summary || "",
        ai_used: Boolean(analyzed.ai_used),
        fallback_reason: analyzed.fallback_reason ?? null,
      });
      setQualityCheck(qualityData);
      setState("analyzed");
    } catch (err) {
      setAnalysis({
        theme: "other",
        urgency: 0.3,
        urgencyLabel: "Low",
        description: "Unable to reach AI image analysis service. Photo can still be submitted for manual review.",
        facility_type: null,
        issue_summary: "Citizen submitted a photo — manual review needed.",
        ai_used: false,
        fallback_reason: err instanceof Error ? err.message : "Backend unreachable",
      });
      setQualityCheck(null);
      setState("analyzed");
    }
  };

  const submitPhoto = async () => {
    if (!analysis) return;
    setState("submitting");
    try {
      let payloadContent = imageBase64;
      if (!payloadContent && imageFile) {
        payloadContent = await fileToBase64(imageFile);
      }

      const res = await fetch(`${apiBase}/submissions`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          media_type: "image",
          content: payloadContent || `[Photo submission] ${analysis.theme}: ${analysis.description}`,
          original_language: lang === "hi" ? "hi-IN" : lang === "te" ? "te-IN" : "en-IN",
          source: "web",
          quality_score: qualityCheck?.score ?? 100.0,
          quality_suggestions: qualityCheck?.suggestions ?? [],
          user_id: userId,
        }),
      });
      if (!res.ok) {
        throw new Error(`Submission failed (${res.status})`);
      }
      const data = await res.json();
      onSubmitted(data.id);
    } catch {
      alert("Submission failed. Please try again.");
      setState("analyzed");
    }
  };

  return (
    <div className="animate-fade-in flex flex-col">
      <button onClick={onBack} className="self-start flex items-center gap-2 text-slate-400 hover:text-white mb-6 transition-colors">
        <ArrowLeft className="w-4 h-4" />
        <span className="text-sm">Back</span>
      </button>
      <h2 className="text-xl font-semibold text-white mb-6">{t.title}</h2>

      {/* Upload area */}
      {state === "idle" && (
        <div
          className="glass-card p-10 flex flex-col items-center gap-4 border-dashed border-2 border-slate-600 hover:border-saffron-500 transition-colors cursor-pointer"
          onClick={() => inputRef.current?.click()}
          onDrop={handleDrop}
          onDragOver={(e) => e.preventDefault()}
        >
          <div className="w-16 h-16 rounded-2xl bg-saffron-500/20 flex items-center justify-center">
            <Upload className="w-8 h-8 text-saffron-400" />
          </div>
          <p className="text-slate-400 text-sm text-center">{t.drag}</p>
          <span className="px-5 py-2 rounded-xl text-sm font-semibold text-white" style={{ background: "linear-gradient(135deg, #f97316, #ea580c)" }}>
            <Camera className="w-4 h-4 inline mr-2" />
            {lang === "hi" ? "कैमरा / गैलरी" : lang === "te" ? "కెమెరా / గ్యాలరీ" : "Camera / Gallery"}
          </span>
          <input ref={inputRef} type="file" accept="image/*" capture="environment" className="hidden" onChange={handleInputChange} />
        </div>
      )}

      {/* Preview + analyze */}
      {(state === "preview" || state === "analyzing" || state === "analyzed") && imageUrl && (
        <div className="flex flex-col gap-4">
          <div className="relative w-full rounded-xl overflow-hidden border border-slate-700">
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src={imageUrl} alt="Uploaded" className="w-full max-h-64 object-cover" />
            {state === "analyzing" && (
              <div className="absolute inset-0 bg-black/60 flex flex-col items-center justify-center gap-3">
                <Loader2 className="w-8 h-8 text-saffron-400 animate-spin" />
                <p className="text-white text-sm font-medium">{t.analyzing}</p>
                <div className="w-40 h-1 bg-slate-700 rounded-full overflow-hidden">
                  <div className="h-full bg-saffron-500 animate-pulse" style={{ width: "70%" }} />
                </div>
              </div>
            )}
          </div>

          {state === "analyzed" && analysis && (
            <div className={`glass-card p-5 border-l-4 ${analysis.ai_used ? "border-saffron-500" : "border-amber-500"}`}>
              <div className="flex items-center gap-2 mb-3">
                {analysis.ai_used ? (
                  <>
                    <CheckCircle2 className="w-5 h-5 text-emerald-400 shrink-0" />
                    <span className="text-sm font-semibold text-emerald-400">
                      Gemini 2.5 Flash Analysis Complete
                    </span>
                  </>
                ) : (
                  <>
                    <AlertCircle className="w-5 h-5 text-amber-400 shrink-0" />
                    <span className="text-sm font-semibold text-amber-400">
                      Fallback Mode — AI Image Analysis Unavailable
                    </span>
                  </>
                )}
              </div>
              {!analysis.ai_used && analysis.fallback_reason && (
                <p className="text-xs text-amber-300/90 mb-3">
                  {analysis.fallback_reason} You can still submit this photo for manual review.
                </p>
              )}
              <div className="grid grid-cols-2 gap-3 text-sm">
                <div>
                  <div className="text-xs text-slate-500 uppercase tracking-wider mb-1">Theme Detected</div>
                  <div className="text-white font-semibold capitalize">{analysis.theme}</div>
                </div>
                <div>
                  <div className="text-xs text-slate-500 uppercase tracking-wider mb-1">Urgency</div>
                  <div className={`font-semibold ${analysis.urgencyLabel === "Critical" ? "text-red-400" : analysis.urgencyLabel === "High" ? "text-orange-400" : "text-yellow-400"}`}>
                    {analysis.urgencyLabel} ({Math.round(analysis.urgency * 100)}%)
                  </div>
                </div>
              </div>
              <p className="text-slate-300 text-sm mt-3">{analysis.description}</p>
            </div>
          )}

          {state === "analyzed" && qualityCheck && qualityCheck.score < 65 && (
            <div className="mt-2">
              <QualityWarning
                score={qualityCheck.score}
                suggestions={qualityCheck.suggestions}
                lang={lang}
                onProceed={submitPhoto}
                onImprove={() => { setState("idle"); setImageUrl(null); setImageBase64(null); setAnalysis(null); setQualityCheck(null); }}
              />
            </div>
          )}

          <div className="flex gap-3">
            <button
              onClick={() => { setState("idle"); setImageUrl(null); setImageBase64(null); setAnalysis(null); }}
              className="flex-1 py-3 rounded-xl border border-slate-600 text-slate-300 font-semibold text-sm hover:bg-white/5 transition-colors"
            >
              {lang === "hi" ? "दोबारा चुनें" : lang === "te" ? "మళ్ళీ ఎంచుకోండి" : "Retake"}
            </button>
            {state === "preview" && (
              <button
                id="analyze-photo-btn"
                onClick={runAnalysis}
                className="flex-1 flex items-center justify-center gap-2 py-3 rounded-xl font-semibold text-white text-sm"
                style={{ background: "linear-gradient(135deg, #f97316, #ea580c)" }}
              >
                <Camera className="w-4 h-4" />
                {t.analyze}
              </button>
            )}
            {state === "analyzed" && (!qualityCheck || qualityCheck.score >= 65) && (
              <button
                id="submit-photo-btn"
                onClick={submitPhoto}
                className="flex-1 flex items-center justify-center gap-2 py-3 rounded-xl font-semibold text-white text-sm"
                style={{ background: "linear-gradient(135deg, #1e88ed, #1671da)" }}
              >
                {t.submit}
              </button>
            )}
          </div>
        </div>
      )}

      {state === "submitting" && (
        <div className="flex flex-col items-center gap-4 py-10">
          <Loader2 className="w-10 h-10 text-brand-400 animate-spin" />
          <p className="text-white font-medium">{lang === "hi" ? "भेजा जा रहा है..." : lang === "te" ? "సమర్పిస్తోంది..." : "Submitting..."}</p>
        </div>
      )}
    </div>
  );
}
