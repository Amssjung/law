import { invoke } from "@tauri-apps/api/core";
import { useEffect, useState } from "react";

type Material = {
  original_name: string;
  version_number: number;
  pages: { page_number: number; text: string }[];
};

export function Comparison() {
  const [material, setMaterial] = useState<Material | null>(null);
  useEffect(() => {
    void invoke<Material | null>("take_comparison").then(setMaterial).catch(() => setMaterial(null));
  }, []);
  if (!material) return <p className="p-5">请从主窗口重新打开材料。</p>;
  return (
    <main className="mx-auto max-w-3xl space-y-5 break-words p-6">
      <h1 className="text-xl font-semibold">{material.original_name} · 第 {material.version_number} 版</h1>
      <p className="text-sm text-stone-600">只读解析文本，核对原件请返回主窗口。</p>
      {material.pages.map((page) => (
        <article key={page.page_number} className="rounded-lg border p-4">
          <h2 className="mb-3 font-semibold">第 {page.page_number} 页</h2>
          <p className="whitespace-pre-wrap">{page.text || "本页没有可用文本"}</p>
        </article>
      ))}
    </main>
  );
}
