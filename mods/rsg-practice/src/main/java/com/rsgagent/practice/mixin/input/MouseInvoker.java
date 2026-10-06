package com.rsgagent.practice.mixin.input;

import net.minecraft.client.Mouse;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.gen.Accessor;
import org.spongepowered.asm.mixin.gen.Invoker;

/**
 * Remote input delivers mouse events through vanilla's own (private) GLFW handlers, so screens,
 * key bindings, drags and the macOS Ctrl+click rule behave exactly as for a real mouse.
 * {@code activeButton} is reset by the silent hard release. Owner: input.
 */
@Mixin(Mouse.class)
public interface MouseInvoker {
    @Invoker("onMouseButton")
    void rsgp$onMouseButton(long window, int button, int action, int mods);

    @Invoker("onCursorPos")
    void rsgp$onCursorPos(long window, double x, double y);

    @Invoker("onMouseScroll")
    void rsgp$onMouseScroll(long window, double horizontal, double vertical);

    @Accessor("activeButton")
    void rsgp$setActiveButton(int button);
}
