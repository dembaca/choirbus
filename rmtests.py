import re,sys
def remove(path, names):
    s=open(path).read()
    for n in names:
        # decorators + def ... up to next top-level statement (def/class/decorator/comment line at col 0 after blank)
        m=re.search(r'(?:^@[^\n]*(?:\n[ \t]+[^\n]*)*\n)*^(?:async )?def '+re.escape(n)+r'\(', s, re.M)
        if not m: print("missing",n); continue
        start=m.start()
        # also include preceding decorators lines belonging directly
        rest=s[m.end():]
        nxt=re.search(r'^(?=[^\s\n#])|^(?=#)', rest, re.M)
        end=m.end()+(nxt.start() if nxt else len(rest))
        s=s[:start]+s[end:]
    open(path,'w').write(s)
if __name__=="__main__":
    remove(sys.argv[1], sys.argv[2:])
