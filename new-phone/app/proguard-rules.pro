# Core's methods are looked up by name from libcore.so.
-keep class app.hatif.jadid.Core { native <methods>; }
# Readable stack traces in the details a user copies for us.
-keepattributes SourceFile,LineNumberTable
-dontobfuscate
