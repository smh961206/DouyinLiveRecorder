import { mdimg } from "mdimg";

const [inputFilename, outputFilename] = process.argv.slice(2);
if (!inputFilename || !outputFilename) {
  throw new Error("Usage: node render_markdown.mjs <input.md> <output.png>");
}

await mdimg({
  inputFilename,
  outputFilename,
  width: 1600,
  cssTemplate: "github",
  // The full Chrome app calls macOS app registration APIs and can abort in
  // headless managed environments. Puppeteer's bundled shell keeps the same
  // Chromium Markdown rendering pipeline without opening a desktop app.
  puppeteerProps: { headless: "shell" },
  cssText: `
    #mdimg-body {
      box-sizing: border-box;
      width: 100%;
      padding: 40px;
      background: #f5f7fa;
    }
    .markdown-body {
      box-sizing: border-box;
      width: 100%;
      max-width: none;
      margin: 0;
      padding: 42px 54px;
      border-left: 8px solid #2b4c7e;
      border-radius: 16px;
      background: #fff;
      color: #343b45;
      font-family: Arial, "Microsoft YaHei", "PingFang SC", sans-serif;
      font-size: 22px;
      line-height: 1.7;
      overflow-wrap: anywhere;
    }
    .markdown-body h1,
    .markdown-body h2,
    .markdown-body h3,
    .markdown-body h4 {
      color: #202b3c;
      line-height: 1.4;
    }
    .markdown-body table {
      display: table !important;
      width: 100% !important;
      max-width: 100%;
      table-layout: auto;
      border-collapse: collapse;
      border-spacing: 0;
    }
    .markdown-body th,
    .markdown-body td {
      padding: 12px 16px;
      border: 1px solid #d8dee8;
      white-space: normal;
      overflow-wrap: anywhere;
      word-break: break-word;
      vertical-align: top;
    }
    .markdown-body thead tr {
      background: #eef2f7;
    }
    .markdown-body tbody tr:nth-child(even) {
      background: #f7f9fc;
    }
    .markdown-body img {
      max-width: 100%;
      height: auto;
    }
  `,
});
