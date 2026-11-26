// Copies static files next to the compiled JS: dist/ is the unpacked extension (load it, or zip it for the store).
import { cpSync, mkdirSync } from "node:fs";

mkdirSync("dist", { recursive: true });
cpSync("static", "dist", { recursive: true });
console.log("extension ready in dist/");
