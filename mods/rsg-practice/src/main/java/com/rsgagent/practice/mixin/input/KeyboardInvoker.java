package com.rsgagent.practice.mixin.input;

import net.minecraft.client.Keyboard;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.gen.Invoker;

/** Character input for text fields through vanilla's (private) GLFW char handler. Owner: input. */
@Mixin(Keyboard.class)
public interface KeyboardInvoker {
    @Invoker("onChar")
    void rsgp$onChar(long window, int codePoint, int mods);
}
