// Static mixin audit for rsg-practice (not part of the Gradle build).
// Checks every mixin listed in the two mixin configs of the REMAPPED jar against the 1.16.1
// intermediary game jar: target classes, injector target methods, @At INVOKE/FIELD targets
// (and ordinals), @ModifyConstant constants, @Shadow members and @Accessor/@Invoker names.
// Usage (ASM 9 jars from the Gradle cache):
//   CP=<asm-9.x.jar>:<asm-tree-9.x.jar>
//   javac -cp "$CP" -d /tmp/audit tools/MixinAudit.java
//   java -cp "$CP:/tmp/audit" MixinAudit \
//     ~/.gradle/caches/fabric-loom/minecraftMaven/net/minecraft/minecraft-merged-intermediary/<ver>/minecraft-merged-intermediary-<ver>.jar \
//     build/libs/rsg-practice-0.1.0.jar | grep -v '^ok'
import org.objectweb.asm.*;
import org.objectweb.asm.tree.*;
import java.util.*;
import java.util.zip.*;
import java.io.*;
import java.util.regex.*;

public class MixinAudit {
    static Map<String, byte[]> game = new HashMap<>(), mod = new HashMap<>();
    static Map<String, ClassNode> cache = new HashMap<>();
    static int errors = 0, checks = 0;
    static void load(String jar, Map<String, byte[]> into) throws IOException {
        try (ZipFile z = new ZipFile(jar)) {
            for (Enumeration<? extends ZipEntry> e = z.entries(); e.hasMoreElements();) {
                ZipEntry en = e.nextElement();
                try (InputStream in = z.getInputStream(en)) { into.put(en.getName(), in.readAllBytes()); }
            }
        }
    }
    static ClassNode cls(String internal) {
        if (cache.containsKey(internal)) return cache.get(internal);
        byte[] b = game.get(internal + ".class");
        if (b == null) b = mod.get(internal + ".class");
        ClassNode cn = null;
        if (b != null) { cn = new ClassNode(); new ClassReader(b).accept(cn, 0); }
        cache.put(internal, cn);
        return cn;
    }
    static void err(String m) { errors++; System.out.println("ERROR " + m); }
    static Object av(AnnotationNode a, String k) {
        if (a == null || a.values == null) return null;
        for (int i = 0; i < a.values.size(); i += 2) if (a.values.get(i).equals(k)) return a.values.get(i + 1);
        return null;
    }
    static List<AnnotationNode> anns(List<AnnotationNode> v, List<AnnotationNode> i) {
        List<AnnotationNode> r = new ArrayList<>(); if (v != null) r.addAll(v); if (i != null) r.addAll(i); return r;
    }
    static List<MethodNode> resolve(ClassNode t, String spec) {
        String s = spec; String owner = null;
        if (s.startsWith("L") && s.contains(";")) { owner = s.substring(1, s.indexOf(';')); s = s.substring(s.indexOf(';') + 1); }
        String name = s, desc = null;
        int p = s.indexOf('(');
        if (p >= 0) { name = s.substring(0, p); desc = s.substring(p); }
        List<MethodNode> r = new ArrayList<>();
        for (MethodNode m : t.methods) if (m.name.equals(name) && (desc == null || m.desc.equals(desc))) r.add(m);
        return r;
    }
    static boolean hasMember(String owner, String name, String desc, boolean field) {
        for (String o = owner; o != null;) {
            ClassNode c = cls(o);
            if (c == null) return false;
            if (field) { for (FieldNode f : c.fields) if (f.name.equals(name) && (desc == null || f.desc.equals(desc))) return true; }
            else { for (MethodNode m : c.methods) if (m.name.equals(name) && (desc == null || m.desc.equals(desc))) return true; }
            if (c.interfaces != null) for (String i : c.interfaces) if (hasMember(i, name, desc, field)) return true;
            o = c.superName;
        }
        return false;
    }
    static void checkAt(String where, ClassNode target, MethodNode m, AnnotationNode at, String kind, AnnotationNode outer) {
        String v = (String) av(at, "value");
        String tgt = (String) av(at, "target");
        Integer ord = (Integer) av(at, "ordinal");
        if (v == null) return;
        if (v.equals("HEAD") || v.equals("RETURN") || v.equals("TAIL")) return;
        if (v.equals("INVOKE") || v.equals("INVOKE_ASSIGN") || v.equals("FIELD")) {
            checks++;
            if (tgt == null) { err(where + ": @At(" + v + ") without target"); return; }
            Matcher mm = Pattern.compile("^L([^;]+);([^(:]+)(.*)$").matcher(tgt);
            if (!mm.matches()) { err(where + ": unparsable At target " + tgt); return; }
            String owner = mm.group(1), name = mm.group(2), desc = mm.group(3);
            if (desc.startsWith(":")) desc = desc.substring(1);
            if (desc.isEmpty()) desc = null;
            int count = 0; Set<String> ownersSeen = new TreeSet<>();
            for (AbstractInsnNode in : m.instructions) {
                if (v.startsWith("INVOKE") && in instanceof MethodInsnNode) {
                    MethodInsnNode mi = (MethodInsnNode) in;
                    if (mi.name.equals(name) && (desc == null || mi.desc.equals(desc))) { if (mi.owner.equals(owner)) count++; else ownersSeen.add(mi.owner); }
                } else if (v.equals("FIELD") && in instanceof FieldInsnNode) {
                    FieldInsnNode fi = (FieldInsnNode) in;
                    if (fi.name.equals(name) && (desc == null || fi.desc.equals(desc))) { if (fi.owner.equals(owner)) count++; else ownersSeen.add(fi.owner); }
                }
            }
            if (count == 0) err(where + ": @At(" + v + ", " + tgt + ") not found in " + target.name + "." + m.name + m.desc + (ownersSeen.isEmpty() ? "" : " (same name/desc with owners " + ownersSeen + ")"));
            else if (ord != null && ord >= count) err(where + ": ordinal " + ord + " but only " + count + " matches of " + tgt);
            else System.out.println("ok   " + where + " @At " + v + " " + name + " x" + count);
            return;
        }
        if (v.equals("NEW") || v.equals("CONSTANT") || v.equals("JUMP") || v.equals("LOAD") || v.equals("STORE") || v.equals("INVOKE_STRING")) {
            System.out.println("skip " + where + " @At " + v); return;
        }
        System.out.println("skip " + where + " @At " + v);
    }
    public static void main(String[] a) throws Exception {
        load(a[0], game); load(a[1], mod);
        for (String cfgName : new String[]{"rsg-practice.mixins.json", "rsg-practice.client.mixins.json"}) {
            String json = new String(mod.get(cfgName));
            String pkg = json.replaceAll("(?s).*\"package\"\\s*:\\s*\"([^\"]+)\".*", "$1").replace('.', '/');
            Matcher arr = Pattern.compile("\"(mixins|client|server)\"\\s*:\\s*\\[([^\\]]*)\\]").matcher(json);
            while (arr.find()) {
                Matcher it = Pattern.compile("\"([^\"]+)\"").matcher(arr.group(2));
                while (it.find()) audit(pkg + "/" + it.group(1).replace('.', '/'));
            }
        }
        System.out.println("checks=" + checks + " errors=" + errors);
    }
    @SuppressWarnings("unchecked")
    static void audit(String mixin) {
        ClassNode mc = cls(mixin);
        if (mc == null) { err("mixin class missing: " + mixin); return; }
        List<ClassNode> targets = new ArrayList<>();
        for (AnnotationNode an : anns(mc.visibleAnnotations, mc.invisibleAnnotations)) {
            if (!an.desc.equals("Lorg/spongepowered/asm/mixin/Mixin;")) continue;
            List<Object> vals = (List<Object>) av(an, "value");
            if (vals != null) for (Object o : vals) { String n = ((Type) o).getInternalName(); ClassNode t = cls(n); if (t == null) err(mixin + ": target class missing " + n); else targets.add(t); }
            List<Object> ts = (List<Object>) av(an, "targets");
            if (ts != null) for (Object o : ts) { String n = ((String) o).replace('.', '/'); ClassNode t = cls(n); if (t == null) err(mixin + ": target class missing " + n); else targets.add(t); }
        }
        String sm = mixin.substring(mixin.lastIndexOf('/') + 1);
        if (targets.isEmpty()) { err(sm + ": no targets"); return; }
        for (ClassNode t : targets) {
            for (FieldNode f : mc.fields) for (AnnotationNode an : anns(f.visibleAnnotations, f.invisibleAnnotations)) {
                if (an.desc.contains("/Shadow;")) { checks++; if (!hasMember(t.name, f.name, f.desc, true)) err(sm + ": @Shadow field " + f.name + " " + f.desc + " not in " + t.name); else System.out.println("ok   " + sm + " @Shadow " + f.name); }
            }
            for (MethodNode m : mc.methods) for (AnnotationNode an : anns(m.visibleAnnotations, m.invisibleAnnotations)) {
                String d = an.desc; String where = sm + "." + m.name;
                if (d.contains("/Shadow;")) { checks++; if (!hasMember(t.name, m.name, m.desc, false)) err(where + ": @Shadow method not in " + t.name); else System.out.println("ok   " + where + " @Shadow"); }
                else if (d.contains("/gen/Accessor;") || d.contains("/gen/Invoker;")) {
                    checks++;
                    String v = (String) av(an, "value");
                    if (v == null || v.isEmpty()) { err(where + ": accessor without explicit name"); continue; }
                    boolean field = d.contains("Accessor");
                    if (!hasMember(t.name, v, null, field)) err(where + ": accessor target " + v + " not in " + t.name); else System.out.println("ok   " + where + " accessor " + v);
                } else if (d.matches("Lorg/spongepowered/asm/mixin/injection/(Inject|Redirect|ModifyArg|ModifyArgs|ModifyConstant|ModifyVariable);")) {
                    List<Object> meths = (List<Object>) av(an, "method");
                    if (meths == null) { err(where + ": no method"); continue; }
                    for (Object mo : meths) {
                        checks++;
                        List<MethodNode> res = resolve(t, (String) mo);
                        if (res.isEmpty()) { err(where + ": target method " + mo + " not in " + t.name); continue; }
                        System.out.println("ok   " + where + " -> " + t.name + "." + mo + " (" + res.size() + ")");
                        Object at = av(an, "at");
                        List<AnnotationNode> ats = new ArrayList<>();
                        if (at instanceof AnnotationNode) ats.add((AnnotationNode) at);
                        else if (at instanceof List) for (Object x : (List<Object>) at) ats.add((AnnotationNode) x);
                        for (MethodNode tm : res) for (AnnotationNode atn : ats) checkAt(where, t, tm, atn, d, an);
                        if (d.contains("ModifyConstant")) {
                            List<Object> cs = (List<Object>) av(an, "constant");
                            if (cs != null) for (Object c : cs) {
                                AnnotationNode ca = (AnnotationNode) c;
                                Object lv = av(ca, "longValue"), iv = av(ca, "intValue"), fv = av(ca, "floatValue"), dv = av(ca, "doubleValue");
                                Object want = lv != null ? lv : iv != null ? iv : fv != null ? fv : dv;
                                int n = 0;
                                for (MethodNode tm : res) for (AbstractInsnNode in : tm.instructions) {
                                    if (in instanceof LdcInsnNode && want != null && want.equals(((LdcInsnNode) in).cst)) n++;
                                    if (want instanceof Integer && in instanceof IntInsnNode && ((IntInsnNode) in).operand == (Integer) want) n++;
                                    if (want instanceof Integer && in.getOpcode() >= Opcodes.ICONST_M1 && in.getOpcode() <= Opcodes.ICONST_5 && in.getOpcode() - Opcodes.ICONST_0 == (Integer) want) n++;
                                    if (want instanceof Long && (in.getOpcode() == Opcodes.LCONST_0 || in.getOpcode() == Opcodes.LCONST_1) && in.getOpcode() - Opcodes.LCONST_0 == (Long) want) n++;
                                }
                                checks++;
                                if (n == 0) err(where + ": constant " + want + " not found"); else System.out.println("ok   " + where + " constant " + want + " x" + n);
                            }
                        }
                    }
                }
            }
        }
    }
}
