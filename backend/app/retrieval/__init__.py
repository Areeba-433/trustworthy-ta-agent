"""Retrieval: chunks in, embedded with bge-m3 into ChromaDB (one collection per course); a question in, chunks out.

Everything runs on this machine. The heavy libraries (sentence-transformers, chromadb) are imported only when
something is embedded or searched, so importing this package costs nothing.
"""
