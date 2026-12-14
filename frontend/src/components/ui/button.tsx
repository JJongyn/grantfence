import { cva, type VariantProps } from 'class-variance-authority'
import type { ButtonHTMLAttributes } from 'react'
import { cn } from '../../lib/cn'

const buttonVariants = cva('gf-button', {
  variants: { variant: { primary: 'gf-button-primary', secondary: 'gf-button-secondary', ghost: 'gf-button-ghost', danger: 'gf-button-danger' }, size: { sm: 'gf-button-sm', md: 'gf-button-md' } },
  defaultVariants: { variant: 'secondary', size: 'md' },
})
type Props = ButtonHTMLAttributes<HTMLButtonElement> & VariantProps<typeof buttonVariants>
export function Button({ className, variant, size, ...props }: Props) {
  return <button className={cn(buttonVariants({ variant, size }), className)} {...props} />
}
